/**
 * ProjectBrain v3.1 — Dynamic Uploaded Template Hub (`template_hub.js`)
 *
 * Implements `/app/templates` (`#templateHubTab`) for PM / BA / QC / Tech Lead teams:
 * - Filter bar: Category (`all | pm | ba | qc | tech_lead | general`),
 *   Format (`all | docx | xlsx | markdown | txt | csv`), search box, Cards/Table toggle,
 *   "Upload Template" & "New Markdown Template" triggers.
 * - Template Cards & Table: title, `template_key`, format badge, category/persona badge,
 *   `doc_role`, `v{version}`, `Default`, `Built-in`, tags, and actions (Preview Schema,
 *   Set Default, Clone, Download, Test Render/Export, Edit, Delete).
 * - Upload Modal: multipart upload to `POST /templates/upload` (`.docx,.xlsx,.md,.txt,.csv`),
 *   metadata + optional Excel `sheet_name` & `header_row`, immediate extracted `schema_json`
 *   & warnings preview upon upload.
 * - New / Edit Markdown Template Modal (`POST /templates`, `PUT /templates/{id}`) & Clone Modal.
 * - Schema Inspector Drawer: headings/sections, sheets/tables with `canonical_field` mapping,
 *   detected `{{variables}}`, `sample_preview_md`, and quick Test Render/Export form.
 *
 * Air-gap & security posture:
 * - Zero inline `on*=` attributes (all events bound via `addEventListener`).
 * - Zero external URLs and zero decorative animations.
 * - Strict XSS escaping via `PBWorkbench.escapeHTML(...)` and `PBWorkbench.renderSafeMarkdown(...)`.
 */

import { PBWorkbench } from './workbench_bridge.js';

const esc = (v) => PBWorkbench.escapeHTML(v);

const CATEGORY_OPTIONS = [
    { value: 'all', vi: 'Tất cả vai trò', en: 'All Roles' },
    { value: 'pm', vi: 'PM', en: 'PM' },
    { value: 'ba', vi: 'BA', en: 'BA' },
    { value: 'qc', vi: 'QC / Tester', en: 'QC / Tester' },
    { value: 'tech_lead', vi: 'Tech Lead', en: 'Tech Lead' },
    { value: 'general', vi: 'Chung', en: 'General' }
];

const FORMAT_OPTIONS = [
    { value: 'all', vi: 'Tất cả định dạng', en: 'All Formats' },
    { value: 'docx', vi: 'DOCX', en: 'DOCX' },
    { value: 'xlsx', vi: 'XLSX', en: 'XLSX' },
    { value: 'markdown', vi: 'Markdown', en: 'Markdown' },
    { value: 'txt', vi: 'TXT', en: 'TXT' },
    { value: 'csv', vi: 'CSV', en: 'CSV' }
];

const PERSONA_OPTIONS = [
    { value: 'pm', label: 'PM' },
    { value: 'ba', label: 'BA' },
    { value: 'qc', label: 'QC / Tester' },
    { value: 'tech_lead', label: 'Tech Lead' },
    { value: 'developer', label: 'Developer' },
    { value: 'general', label: 'General' }
];

const DOC_ROLE_SUGGESTIONS = [
    'spec', 'brd', 'srs', 'prd', 'test_plan', 'testcase',
    'api_contract', 'adr', 'release_notes', 'status_report', 'roadmap', 'general'
];

const DEFAULT_STARTER_SAMPLES = [
    {
        kind: 'pm_docx',
        filename: 'PM_Status_Report_Template.docx',
        format_type: 'docx',
        shortVi: 'PM Status (.docx)',
        shortEn: 'PM Status (.docx)',
        title: 'PM Status Report Template',
        description: 'Corporate Project Status Report (.docx) with styled header, milestones & risks table.',
        icon: 'fa-file-word'
    },
    {
        kind: 'ba_docx',
        filename: 'BA_Functional_Spec_Template.docx',
        format_type: 'docx',
        shortVi: 'BA SRS (.docx)',
        shortEn: 'BA SRS (.docx)',
        title: 'BA Functional Specification (SRS) Template',
        description: 'Software Requirements Specification (.docx) with business rules & Gherkin acceptance criteria.',
        icon: 'fa-file-word'
    },
    {
        kind: 'qc_xlsx',
        filename: 'QC_TestCase_Corporate_Template.xlsx',
        format_type: 'xlsx',
        shortVi: 'QC Test Case (.xlsx)',
        shortEn: 'QC Test Case (.xlsx)',
        title: 'QC Test Case Suite Template',
        description: 'Corporate QC Test Case workbook (.xlsx) with 9 canonical columns & summary formula.',
        icon: 'fa-file-excel'
    },
    {
        kind: 'ba_rtm_xlsx',
        filename: 'BA_RTM_Template.xlsx',
        format_type: 'xlsx',
        shortVi: 'BA RTM (.xlsx)',
        shortEn: 'BA RTM (.xlsx)',
        title: 'BA Requirements Traceability Matrix (RTM) Template',
        description: 'Requirements Traceability Matrix (.xlsx) with 7 canonical columns & summary formula.',
        icon: 'fa-file-excel'
    },
    {
        kind: 'pm_md',
        filename: 'PM_BA_Markdown_Template.md',
        format_type: 'markdown',
        shortVi: 'Markdown (.md)',
        shortEn: 'Markdown (.md)',
        title: 'PM / BA Markdown Specification Template',
        description: 'Clean Markdown PRD / Project Brief template with {{variables}} and deliverables table.',
        icon: 'fa-file-code'
    }
];

const RESTRICTED_WRITE_PERSONAS = new Set(['client', 'auditor', 'trainee']);
const RESTRICTED_WRITE_MEMBERSHIPS = new Set(['kb_reader', 'doc_reader']);
const ADMIN_ROLES = new Set(['admin', 'superadmin', 'owner', 'system_admin']);

let hostContainer = null;
let boundContainer = null;
let documentKeydownBound = false;
let initialized = false;
let contextDirty = false;
let listFetchSeq = 0;
let searchDebounceTimer = null;
let pendingUploadFile = null;

const state = {
    projectId: 'default',
    sourceId: '',
    branch: 'main',
    templates: [],
    loading: false,
    error: '',
    filters: {
        category: 'all',
        format: 'all',
        q: '',
        includeGlobal: true,
        viewMode: 'cards' // cards | table
    },
    busyActionId: '',
    starterSamples: DEFAULT_STARTER_SAMPLES.slice(),
    starterSamplesLoaded: false,
    starterSamplesLoading: false,
    starterBarOpen: true,
    downloadingSampleKind: '',
    inspector: {
        open: false,
        loading: false,
        template: null,
        error: '',
        warnings: [],
        activeTab: 'schema', // schema | preview | export
        previewRaw: false,
        exportForm: {
            title: '',
            outputFormat: 'native',
            variables: {},
            markdownContent: '',
            rowsJson: '',
            exporting: false,
            error: ''
        }
    },
    modal: {
        type: null, // upload | create | edit | clone | null
        templateId: '',
        submitting: false,
        error: '',
        uploadResult: null,
        form: {}
    }
};

// =========================================================================
// Localization & Formatting Helpers
// =========================================================================

function getLocale() {
    try {
        const loc = window?.PBI18n?.getLocale?.();
        if (loc === 'vi' || loc === 'en' || loc === 'ja') return loc;
    } catch (_) {
        // Fallback to en
    }
    return 'en';
}

function t(vi, en, ja) {
    const loc = getLocale();
    if (loc === 'vi') return vi;
    if (loc === 'ja' && ja) return ja;
    return en;
}

function formatBadgeLabel(fmt) {
    const norm = String(fmt || 'markdown').trim().toLowerCase();
    if (norm === 'markdown' || norm === 'md') return 'MD';
    return norm.toUpperCase();
}

function formatBadgeClass(fmt) {
    const norm = String(fmt || 'markdown').trim().toLowerCase();
    if (norm === 'docx') return 'tph-fmt-docx';
    if (norm === 'xlsx') return 'tph-fmt-xlsx';
    if (norm === 'csv') return 'tph-fmt-csv';
    if (norm === 'txt') return 'tph-fmt-txt';
    return 'tph-fmt-md';
}

function iconForSampleFormat(fmt) {
    const norm = String(fmt || 'markdown').trim().toLowerCase();
    if (norm === 'docx') return 'fa-file-word';
    if (norm === 'xlsx') return 'fa-file-excel';
    return 'fa-file-code';
}

function getStarterSamples() {
    return Array.isArray(state.starterSamples) && state.starterSamples.length > 0
        ? state.starterSamples
        : DEFAULT_STARTER_SAMPLES;
}

function categoryLabel(cat) {
    const norm = String(cat || 'general').trim().toLowerCase();
    if (norm === 'pm') return 'PM';
    if (norm === 'ba') return 'BA';
    if (norm === 'qc' || norm === 'tester') return 'QC';
    if (norm === 'tech_lead') return 'Tech Lead';
    return 'General';
}

function formatBytes(bytes) {
    const n = Number(bytes || 0);
    if (!Number.isFinite(n) || n <= 0) return '—';
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
    return `${(n / (1024 * 1024)).toFixed(2)} MB`;
}

function slugifyTemplateKey(raw) {
    return String(raw || '')
        .toLowerCase()
        .replace(/\.[^.]+$/, '')
        .replace(/[^a-z0-9_-]+/g, '_')
        .replace(/^[_-]+|[_-]+$/g, '')
        .slice(0, 64);
}

function parseTagsCsv(raw) {
    return String(raw || '')
        .split(',')
        .map((s) => s.trim())
        .filter(Boolean)
        .slice(0, 30);
}

// =========================================================================
// RBAC Helpers
// =========================================================================

function isAdminAccount() {
    const account = PBWorkbench.getAccount();
    if (!account) return true; // Auth-disabled local fallback mirrors backend
    const role = String(account.role || '').trim().toLowerCase();
    return ADMIN_ROLES.has(role);
}

function canWriteTemplates() {
    if (PBWorkbench.isPortalOnly()) return false;
    const account = PBWorkbench.getAccount();
    if (!account) return true;
    if (isAdminAccount()) return true;
    const persona = String(account.primary_persona || account.active_persona || '').trim().toLowerCase();
    const membership = String(account.project_membership_role || '').trim().toLowerCase();
    if (RESTRICTED_WRITE_PERSONAS.has(persona) || RESTRICTED_WRITE_MEMBERSHIPS.has(membership)) {
        return false;
    }
    if (PBWorkbench.hasCapability('doc:write')) return true;
    return String(account.role || '').toLowerCase() === 'collaborator';
}

function canEditTemplate(tpl) {
    if (!tpl || !canWriteTemplates()) return false;
    if (tpl.is_builtin && !isAdminAccount()) return false;
    if (tpl.project_id === '__global__' && !isAdminAccount()) return false;
    return true;
}

function canDeleteTemplate(tpl) {
    if (!tpl || !canWriteTemplates()) return false;
    if (tpl.is_builtin) return false;
    if (tpl.project_id === '__global__' && !isAdminAccount()) return false;
    return true;
}

function canSetDefaultTemplate(tpl) {
    if (!tpl || !canWriteTemplates()) return false;
    if (tpl.project_id === '__global__' && !isAdminAccount()) return false;
    return true;
}

// =========================================================================
// Network & Blob Download Helpers
// =========================================================================

async function extractDetailedError(res, fallback = 'Request failed.') {
    try {
        const cloned = typeof res?.clone === 'function' ? res.clone() : res;
        const data = await cloned.json();
        const cid = data?.correlation_id ? ` [ref: ${data.correlation_id}]` : '';
        if (Array.isArray(data?.detail)) {
            return data.detail.map((item) => item?.msg || String(item)).join('; ') + cid;
        }
        if (data?.detail && typeof data.detail === 'object') {
            return String(data.detail.message || data.detail.error || JSON.stringify(data.detail)) + cid;
        }
        if (data?.detail) return String(data.detail) + cid;
        if (data?.message) return String(data.message) + cid;
    } catch (_) {
        // Non-JSON response body
    }
    return fallback;
}

async function apiJsonSafe(url, options = {}) {
    const res = await PBWorkbench.apiFetch(url, options);
    if (!res.ok) {
        const msg = await extractDetailedError(res, `HTTP ${res.status}`);
        const err = new Error(msg);
        err.status = res.status;
        throw err;
    }
    if (res.status === 204) return null;
    return res.json();
}

function parseFilenameFromDisposition(headerVal, fallbackName) {
    const raw = String(headerVal || '');
    const utf8Match = raw.match(/filename\*\s*=\s*UTF-8''([^;\r\n]+)/i);
    if (utf8Match && utf8Match[1]) {
        try {
            return decodeURIComponent(utf8Match[1]).replace(/[/\\]/g, '_');
        } catch (_) {
            // Fall through
        }
    }
    const stdMatch = raw.match(/filename\s*=\s*"([^"]+)"/i) || raw.match(/filename\s*=\s*([^;\r\n]+)/i);
    if (stdMatch && stdMatch[1]) {
        return stdMatch[1].trim().replace(/^["']|["']$/g, '').replace(/[/\\]/g, '_');
    }
    return fallbackName;
}

async function downloadResponseBlob(res, fallbackName) {
    if (!res.ok) {
        const msg = await extractDetailedError(res, `Download failed (HTTP ${res.status})`);
        throw new Error(msg);
    }
    const disposition = res.headers?.get?.('Content-Disposition') || '';
    const filename = parseFilenameFromDisposition(disposition, fallbackName);
    const blob = await res.blob();
    const objUrl = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = objUrl;
    link.download = filename;
    link.style.display = 'none';
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(() => {
        try {
            URL.revokeObjectURL(objUrl);
        } catch (_) {
            // Ignore cleanup failure
        }
    }, 2000);
    return filename;
}

function effectiveProjectId() {
    return state.projectId || 'default';
}

function extensionForFormat(fmt) {
    const norm = String(fmt || 'markdown').toLowerCase();
    if (norm === 'docx') return '.docx';
    if (norm === 'xlsx') return '.xlsx';
    if (norm === 'csv') return '.csv';
    if (norm === 'txt') return '.txt';
    return '.md';
}

function buildSampleRowsForTemplate(tpl) {
    const schema = tpl?.schema_json || {};
    const sheets = Array.isArray(schema.sheets) ? schema.sheets : [];
    if (sheets.length > 0 && Array.isArray(sheets[0].columns) && sheets[0].columns.length > 0) {
        const sampleRow = {};
        sheets[0].columns.forEach((col, idx) => {
            const key = col.canonical_field || col.header || `col_${idx + 1}`;
            const sampleCell = sheets[0].sample_rows?.[0]?.[idx];
            sampleRow[key] = sampleCell !== undefined && sampleCell !== '' ? String(sampleCell) : `Sample ${col.header || key}`;
        });
        return [sampleRow];
    }
    const tables = Array.isArray(schema.tables) ? schema.tables : [];
    if (tables.length > 0 && Array.isArray(tables[0].headers) && tables[0].headers.length > 0) {
        const sampleRow = {};
        tables[0].headers.forEach((hdr, idx) => {
            const key = tables[0].canonical_fields?.[idx] || hdr || `col_${idx + 1}`;
            const sampleCell = tables[0].sample_rows?.[0]?.[idx];
            sampleRow[key] = sampleCell !== undefined && sampleCell !== '' ? String(sampleCell) : `Sample ${hdr}`;
        });
        return [sampleRow];
    }
    return [];
}

function initExportFormFromTemplate(tpl) {
    const vars = Array.isArray(tpl?.variables) ? tpl.variables : [];
    const schemaVars = Array.isArray(tpl?.schema_json?.variables) ? tpl.schema_json.variables : [];
    const allVars = Array.from(new Set([...vars, ...schemaVars].filter(Boolean)));
    const varMap = {};
    allVars.forEach((v) => {
        if (v === 'project_name' || v === 'project_id') {
            varMap[v] = effectiveProjectId();
        } else if (v === 'date') {
            varMap[v] = new Date().toISOString().slice(0, 10);
        } else {
            varMap[v] = `Sample ${v}`;
        }
    });
    const sampleRows = buildSampleRowsForTemplate(tpl);
    state.inspector.exportForm = {
        title: `${tpl?.title || tpl?.template_key || 'Template'} Sample`,
        outputFormat: 'native',
        variables: varMap,
        markdownContent: tpl?.sample_preview_md || tpl?.markdown_template || `# ${tpl?.title || 'Sample Document'}\n\nGenerated preview content.`,
        rowsJson: sampleRows.length > 0 ? JSON.stringify(sampleRows, null, 2) : '',
        exporting: false,
        error: ''
    };
}

// =========================================================================
// API Operations
// =========================================================================

export async function loadTemplates(overrides = {}) {
    if (PBWorkbench.isPortalOnly()) return [];
    const seq = ++listFetchSeq;
    state.loading = true;
    state.error = '';
    renderMainView();

    const params = new URLSearchParams();
    params.set('project_id', overrides.projectId || effectiveProjectId());
    params.set('include_global', String(state.filters.includeGlobal));
    params.set('active_only', 'true');
    if (state.filters.category && state.filters.category !== 'all') {
        params.set('category', state.filters.category);
    }
    if (state.filters.format && state.filters.format !== 'all') {
        params.set('format_type', state.filters.format);
    }
    if (state.filters.q && state.filters.q.trim()) {
        params.set('q', state.filters.q.trim());
    }

    try {
        const data = await apiJsonSafe(`/templates?${params.toString()}`);
        if (seq !== listFetchSeq) return state.templates;
        state.templates = Array.isArray(data?.templates) ? data.templates : [];
        return state.templates;
    } catch (err) {
        if (seq !== listFetchSeq) return state.templates;
        state.error = err?.message || t('Không thể tải danh sách template.', 'Failed to load templates.');
        PBWorkbench.showToast(state.error, 'error');
        return [];
    } finally {
        if (seq === listFetchSeq) {
            state.loading = false;
            renderMainView();
        }
    }
}

export async function previewTemplate(templateId, opts = {}) {
    if (!templateId) return null;
    state.inspector.open = true;
    state.inspector.loading = true;
    state.inspector.error = '';
    state.inspector.warnings = Array.isArray(opts.warnings) ? opts.warnings : [];
    state.inspector.activeTab = opts.activeTab || 'schema';
    state.inspector.previewRaw = false;
    renderMainView();

    try {
        const params = new URLSearchParams({ project_id: effectiveProjectId() });
        const data = await apiJsonSafe(`/templates/${encodeURIComponent(templateId)}?${params.toString()}`);
        const tpl = data?.template || null;
        state.inspector.template = tpl;
        if (tpl) {
            initExportFormFromTemplate(tpl);
        }
        return tpl;
    } catch (err) {
        state.inspector.error = err?.message || t('Không thể tải chi tiết template.', 'Failed to load template details.');
        PBWorkbench.showToast(state.inspector.error, 'error');
        return null;
    } finally {
        state.inspector.loading = false;
        renderMainView();
    }
}

export async function loadStarterSamples() {
    if (PBWorkbench.isPortalOnly() || state.starterSamplesLoaded || state.starterSamplesLoading) {
        return getStarterSamples();
    }
    state.starterSamplesLoading = true;
    try {
        const params = new URLSearchParams();
        const proj = effectiveProjectId();
        if (proj) params.set('project_id', proj);
        const query = params.toString() ? `?${params.toString()}` : '';
        const data = await apiJsonSafe(`/templates/samples${query}`);
        const remote = Array.isArray(data?.samples) ? data.samples : [];
        if (remote.length > 0) {
            const defaultsByKind = new Map(DEFAULT_STARTER_SAMPLES.map((item) => [item.kind, item]));
            const merged = remote
                .map((entry) => {
                    const kind = String(entry?.kind || '').trim().toLowerCase();
                    const base = defaultsByKind.get(kind) || {};
                    return {
                        ...base,
                        ...entry,
                        kind: kind || base.kind || '',
                        filename: entry?.filename || base.filename || `${kind || 'sample'}_template`,
                        format_type: entry?.format_type || base.format_type || 'markdown',
                        shortVi: base.shortVi || entry?.title || kind,
                        shortEn: base.shortEn || entry?.title || kind,
                        icon: base.icon || iconForSampleFormat(entry?.format_type)
                    };
                })
                .filter((item) => Boolean(item.kind));
            if (merged.length > 0) {
                state.starterSamples = merged;
                state.starterSamplesLoaded = true;
                renderMainView();
            }
        }
    } catch (_) {
        // Silent fallback to DEFAULT_STARTER_SAMPLES
    } finally {
        state.starterSamplesLoading = false;
    }
    return getStarterSamples();
}

export async function downloadStarterSample(kind) {
    const normKind = String(kind || '').trim().toLowerCase();
    if (!normKind) return;
    const sample = getStarterSamples().find((item) => item.kind === normKind);
    const fallbackName = sample?.filename || `${normKind}_template`;

    if (state.modal.type === 'upload') {
        syncUploadFormFromDom();
    }
    state.downloadingSampleKind = normKind;
    renderMainView();

    try {
        const params = new URLSearchParams();
        const proj = effectiveProjectId();
        if (proj) params.set('project_id', proj);
        const query = params.toString() ? `?${params.toString()}` : '';
        const res = await PBWorkbench.apiFetch(`/templates/samples/${encodeURIComponent(normKind)}${query}`);
        const fname = await downloadResponseBlob(res, fallbackName);
        PBWorkbench.showToast(
            t(`Đã tải file mẫu ${fname}.`, `Downloaded starter sample ${fname}.`),
            'success',
            2800
        );
    } catch (err) {
        PBWorkbench.showToast(
            err?.message || t('Không thể tải file mẫu khởi tạo.', 'Failed to download starter template.'),
            'error'
        );
    } finally {
        state.downloadingSampleKind = '';
        renderMainView();
    }
}

export function openUploadModal(defaults = {}) {
    if (!canWriteTemplates()) {
        PBWorkbench.showToast(
            t('Tài khoản của bạn chỉ có quyền xem template.', 'Your account does not have permission to upload templates.'),
            'warning'
        );
        return;
    }
    void loadStarterSamples();
    pendingUploadFile = null;
    state.modal = {
        type: 'upload',
        templateId: '',
        submitting: false,
        error: '',
        uploadResult: null,
        form: {
            fileName: '',
            title: defaults.title || '',
            template_key: defaults.template_key || '',
            category: defaults.category || (state.filters.category !== 'all' ? state.filters.category : 'ba'),
            target_persona: defaults.target_persona || (state.filters.category !== 'all' ? state.filters.category : 'ba'),
            doc_role: defaults.doc_role || 'spec',
            description: defaults.description || '',
            tags: defaults.tags || '',
            is_default: Boolean(defaults.is_default),
            sheet_name: '',
            header_row: '',
            scope: 'project'
        }
    };
    renderMainView();
}

function openCreateMarkdownModal() {
    if (!canWriteTemplates()) {
        PBWorkbench.showToast(
            t('Tài khoản của bạn không có quyền tạo template.', 'Your account does not have permission to create templates.'),
            'warning'
        );
        return;
    }
    const defaultCat = state.filters.category !== 'all' ? state.filters.category : 'ba';
    state.modal = {
        type: 'create',
        templateId: '',
        submitting: false,
        error: '',
        uploadResult: null,
        form: {
            title: '',
            template_key: '',
            category: defaultCat,
            target_persona: defaultCat,
            doc_role: 'spec',
            description: '',
            tags: '',
            is_default: false,
            scope: 'project',
            markdown_template: '# {{title}}\n\n## 1. Overview\n{{overview}}\n\n## 2. Requirements\n| ID | Requirement | Priority |\n|---|---|---|\n| REQ-01 | ... | P1 |\n'
        }
    };
    renderMainView();
}

async function openEditModal(templateId) {
    if (!templateId) return;
    try {
        const params = new URLSearchParams({ project_id: effectiveProjectId() });
        const data = await apiJsonSafe(`/templates/${encodeURIComponent(templateId)}?${params.toString()}`);
        const tpl = data?.template;
        if (!tpl) return;
        if (!canEditTemplate(tpl)) {
            PBWorkbench.showToast(
                t('Không thể chỉnh sửa template mặc định hệ thống.', 'Built-in or global templates can only be edited by administrators.'),
                'warning'
            );
            return;
        }
        state.modal = {
            type: 'edit',
            templateId: tpl.id,
            submitting: false,
            error: '',
            uploadResult: null,
            form: {
                project_id: tpl.project_id,
                format_type: tpl.format_type || 'markdown',
                template_key: tpl.template_key || '',
                title: tpl.title || '',
                category: tpl.category || 'general',
                target_persona: tpl.target_persona || 'ba',
                doc_role: tpl.doc_role || 'spec',
                description: tpl.description || '',
                tags: Array.isArray(tpl.tags) ? tpl.tags.join(', ') : '',
                is_default: Boolean(tpl.is_default),
                is_active: tpl.is_active !== false,
                markdown_template: tpl.markdown_template || ''
            }
        };
        renderMainView();
    } catch (err) {
        PBWorkbench.showToast(err?.message || 'Failed to load template for editing.', 'error');
    }
}

function openCloneModal(tpl) {
    if (!tpl || !canWriteTemplates()) return;
    const baseKey = slugifyTemplateKey(`${tpl.template_key || 'template'}_custom`) || 'custom_template';
    state.modal = {
        type: 'clone',
        templateId: tpl.id,
        submitting: false,
        error: '',
        uploadResult: null,
        form: {
            sourceTitle: tpl.title || tpl.template_key,
            sourceFormat: tpl.format_type || 'markdown',
            new_template_key: baseKey,
            new_title: `${tpl.title || tpl.template_key} (Copy)`
        }
    };
    renderMainView();
}

function closeModal() {
    pendingUploadFile = null;
    state.modal = {
        type: null,
        templateId: '',
        submitting: false,
        error: '',
        uploadResult: null,
        form: {}
    };
    renderMainView();
}

async function handleSetDefault(tpl) {
    if (!tpl || !canSetDefaultTemplate(tpl)) {
        PBWorkbench.showToast(
            t('Hãy nhân bản (Clone) template hệ thống vào dự án trước khi đặt làm mặc định.', 'Clone global templates into your project before setting them as default.'),
            'warning'
        );
        return;
    }
    state.busyActionId = tpl.id;
    renderMainView();
    try {
        await apiJsonSafe(`/templates/${encodeURIComponent(tpl.id)}/set-default`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                project_id: tpl.project_id === '__global__' ? '__global__' : effectiveProjectId(),
                target_persona: tpl.target_persona || 'ba',
                doc_role: tpl.doc_role || 'spec'
            })
        });
        PBWorkbench.showToast(
            t(`Đã đặt "${tpl.title}" làm template mặc định.`, `"${tpl.title}" set as default template.`),
            'success'
        );
        await loadTemplates();
        if (state.inspector.open && state.inspector.template?.id === tpl.id) {
            await previewTemplate(tpl.id, { activeTab: state.inspector.activeTab });
        }
    } catch (err) {
        PBWorkbench.showToast(err?.message || 'Failed to set default template.', 'error');
    } finally {
        state.busyActionId = '';
        renderMainView();
    }
}

async function handleDownloadTemplate(tpl) {
    if (!tpl) return;
    state.busyActionId = tpl.id;
    renderMainView();
    try {
        const params = new URLSearchParams({ project_id: effectiveProjectId() });
        const res = await PBWorkbench.apiFetch(`/templates/${encodeURIComponent(tpl.id)}/download?${params.toString()}`);
        const fallback = tpl.original_filename || `${slugifyTemplateKey(tpl.template_key) || 'template'}${extensionForFormat(tpl.format_type)}`;
        const fname = await downloadResponseBlob(res, fallback);
        PBWorkbench.showToast(t(`Đã tải xuống ${fname}.`, `Downloaded ${fname}.`), 'success', 2600);
    } catch (err) {
        PBWorkbench.showToast(err?.message || 'Download failed.', 'error');
    } finally {
        state.busyActionId = '';
        renderMainView();
    }
}

async function handleDeleteTemplate(tpl) {
    if (!tpl || !canDeleteTemplate(tpl)) {
        PBWorkbench.showToast(
            t('Không thể xóa template hệ thống.', 'Built-in templates cannot be deleted.'),
            'warning'
        );
        return;
    }
    const confirmed = await PBWorkbench.confirmAction({
        title: t('Xóa Template', 'Delete Template'),
        message: t(
            `Bạn có chắc muốn xóa template "${tpl.title}" (${tpl.template_key})? Hành động này không thể hoàn tác.`,
            `Delete template "${tpl.title}" (${tpl.template_key})? This action cannot be undone.`
        ),
        confirmLabel: t('Xóa', 'Delete'),
        danger: true
    });
    if (!confirmed) return;

    state.busyActionId = tpl.id;
    renderMainView();
    try {
        const params = new URLSearchParams({
            project_id: tpl.project_id === '__global__' ? '__global__' : effectiveProjectId()
        });
        await apiJsonSafe(`/templates/${encodeURIComponent(tpl.id)}?${params.toString()}`, {
            method: 'DELETE'
        });
        PBWorkbench.showToast(t('Đã xóa template.', 'Template deleted.'), 'success');
        if (state.inspector.open && state.inspector.template?.id === tpl.id) {
            state.inspector.open = false;
            state.inspector.template = null;
        }
        await loadTemplates();
    } catch (err) {
        PBWorkbench.showToast(err?.message || 'Failed to delete template.', 'error');
    } finally {
        state.busyActionId = '';
        renderMainView();
    }
}

async function submitUploadModal(formEl) {
    const file = pendingUploadFile || formEl.querySelector('#tphUploadFileInput')?.files?.[0] || null;
    if (!file) {
        state.modal.error = t('Vui lòng chọn tệp template (.docx, .xlsx, .md, .txt, .csv).', 'Please select a template file (.docx, .xlsx, .md, .txt, .csv).');
        renderMainView();
        return;
    }

    const title = formEl.querySelector('#tphUploadTitle')?.value.trim() || '';
    const templateKey = formEl.querySelector('#tphUploadKey')?.value.trim() || '';
    const category = formEl.querySelector('#tphUploadCategory')?.value || 'ba';
    const targetPersona = formEl.querySelector('#tphUploadPersona')?.value || category;
    const docRole = formEl.querySelector('#tphUploadDocRole')?.value.trim() || 'spec';
    const description = formEl.querySelector('#tphUploadDesc')?.value.trim() || '';
    const tagsRaw = formEl.querySelector('#tphUploadTags')?.value || '';
    const isDefault = Boolean(formEl.querySelector('#tphUploadIsDefault')?.checked);
    const sheetName = formEl.querySelector('#tphUploadSheetName')?.value.trim() || '';
    const headerRow = formEl.querySelector('#tphUploadHeaderRow')?.value.trim() || '';
    const scopeVal = formEl.querySelector('#tphUploadScope')?.value || 'project';
    const targetProj = (scopeVal === '__global__' && isAdminAccount()) ? '__global__' : effectiveProjectId();

    state.modal.form = {
        ...state.modal.form,
        fileName: file.name,
        title,
        template_key: templateKey,
        category,
        target_persona: targetPersona,
        doc_role: docRole,
        description,
        tags: tagsRaw,
        is_default: isDefault,
        sheet_name: sheetName,
        header_row: headerRow,
        scope: scopeVal
    };

    const fd = new FormData();
    fd.append('file', file);
    fd.append('project_id', targetProj);
    if (templateKey) fd.append('template_key', templateKey);
    fd.append('title', title || file.name.replace(/\.[^.]+$/, ''));
    fd.append('category', category);
    fd.append('target_persona', targetPersona);
    fd.append('doc_role', docRole);
    fd.append('description', description);
    fd.append('tags_json', JSON.stringify(parseTagsCsv(tagsRaw)));
    fd.append('is_default', isDefault ? 'true' : 'false');
    if (sheetName) fd.append('sheet_name', sheetName);
    if (headerRow) fd.append('header_row', headerRow);

    state.modal.submitting = true;
    state.modal.error = '';
    renderMainView();

    try {
        const data = await apiJsonSafe('/templates/upload', {
            method: 'POST',
            body: fd
        });
        state.modal.uploadResult = data;
        PBWorkbench.showToast(
            t('Tải lên và trích xuất schema template thành công!', 'Template uploaded and schema extracted!'),
            'success'
        );
        await loadTemplates();
    } catch (err) {
        state.modal.error = err?.message || t('Tải lên template thất bại.', 'Template upload failed.');
        PBWorkbench.showToast(state.modal.error, 'error');
    } finally {
        state.modal.submitting = false;
        renderMainView();
    }
}

async function submitCreateOrEditMarkdownModal(formEl) {
    const isEdit = state.modal.type === 'edit';
    const title = formEl.querySelector('#tphMdTitle')?.value.trim() || '';
    const templateKey = formEl.querySelector('#tphMdKey')?.value.trim() || '';
    const category = formEl.querySelector('#tphMdCategory')?.value || 'ba';
    const targetPersona = formEl.querySelector('#tphMdPersona')?.value || category;
    const docRole = formEl.querySelector('#tphMdDocRole')?.value.trim() || 'spec';
    const description = formEl.querySelector('#tphMdDesc')?.value.trim() || '';
    const tagsRaw = formEl.querySelector('#tphMdTags')?.value || '';
    const isDefault = Boolean(formEl.querySelector('#tphMdIsDefault')?.checked);
    const mdEl = formEl.querySelector('#tphMdBody');
    const markdownTemplate = mdEl ? mdEl.value : state.modal.form.markdown_template || '';
    const scopeVal = formEl.querySelector('#tphMdScope')?.value || 'project';

    state.modal.form = {
        ...state.modal.form,
        title,
        template_key: templateKey,
        category,
        target_persona: targetPersona,
        doc_role: docRole,
        description,
        tags: tagsRaw,
        is_default: isDefault,
        markdown_template: markdownTemplate,
        scope: scopeVal
    };

    if (!title) {
        state.modal.error = t('Vui lòng nhập tiêu đề template.', 'Template title is required.');
        renderMainView();
        return;
    }
    if (!isEdit && !templateKey) {
        state.modal.error = t('Vui lòng nhập mã template_key.', 'template_key is required.');
        renderMainView();
        return;
    }
    if (!isEdit && !markdownTemplate.trim()) {
        state.modal.error = t('Vui lòng nhập nội dung Markdown template.', 'Markdown template content is required.');
        renderMainView();
        return;
    }

    state.modal.submitting = true;
    state.modal.error = '';
    renderMainView();

    try {
        let savedTpl = null;
        if (isEdit) {
            const payload = {
                project_id: state.modal.form.project_id || effectiveProjectId(),
                title,
                description,
                category,
                target_persona: targetPersona,
                doc_role: docRole,
                tags: parseTagsCsv(tagsRaw),
                is_default: isDefault
            };
            if (mdEl) {
                payload.markdown_template = markdownTemplate;
            }
            const res = await apiJsonSafe(`/templates/${encodeURIComponent(state.modal.templateId)}`, {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload)
            });
            savedTpl = res?.template || null;
            PBWorkbench.showToast(t('Đã cập nhật template.', 'Template updated.'), 'success');
        } else {
            const targetProj = (scopeVal === '__global__' && isAdminAccount()) ? '__global__' : effectiveProjectId();
            const payload = {
                project_id: targetProj,
                template_key: templateKey,
                title,
                markdown_template: markdownTemplate,
                category,
                target_persona: targetPersona,
                doc_role: docRole,
                description,
                tags: parseTagsCsv(tagsRaw),
                is_default: isDefault
            };
            const res = await apiJsonSafe('/templates', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload)
            });
            savedTpl = res?.template || null;
            PBWorkbench.showToast(t('Đã tạo Markdown template mới.', 'Markdown template created.'), 'success');
        }
        closeModal();
        await loadTemplates();
        if (savedTpl?.id && state.inspector.open) {
            await previewTemplate(savedTpl.id, { activeTab: state.inspector.activeTab });
        }
    } catch (err) {
        state.modal.error = err?.message || 'Failed to save template.';
        PBWorkbench.showToast(state.modal.error, 'error');
        state.modal.submitting = false;
        renderMainView();
    }
}

async function submitCloneModal(formEl) {
    const newKey = formEl.querySelector('#tphCloneKey')?.value.trim() || '';
    const newTitle = formEl.querySelector('#tphCloneTitle')?.value.trim() || '';
    state.modal.form = { ...state.modal.form, new_template_key: newKey, new_title: newTitle };

    if (!newKey) {
        state.modal.error = t('Vui lòng nhập template_key mới.', 'New template_key is required.');
        renderMainView();
        return;
    }

    state.modal.submitting = true;
    state.modal.error = '';
    renderMainView();

    try {
        const res = await apiJsonSafe(`/templates/${encodeURIComponent(state.modal.templateId)}/clone`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                project_id: effectiveProjectId(),
                new_template_key: newKey,
                new_title: newTitle || undefined
            })
        });
        PBWorkbench.showToast(t('Đã nhân bản template vào dự án.', 'Template cloned into project.'), 'success');
        const clonedId = res?.template?.id;
        closeModal();
        await loadTemplates();
        if (clonedId) {
            await previewTemplate(clonedId, { activeTab: 'schema' });
        }
    } catch (err) {
        state.modal.error = err?.message || 'Failed to clone template.';
        PBWorkbench.showToast(state.modal.error, 'error');
        state.modal.submitting = false;
        renderMainView();
    }
}

async function submitTestRenderExport(formEl) {
    const tpl = state.inspector.template;
    if (!tpl?.id) return;

    const ef = state.inspector.exportForm;
    ef.title = formEl.querySelector('#tphExportTitle')?.value.trim() || tpl.title || tpl.template_key;
    ef.outputFormat = formEl.querySelector('#tphExportFormat')?.value || 'native';
    ef.markdownContent = formEl.querySelector('#tphExportMarkdown')?.value ?? '';
    ef.rowsJson = formEl.querySelector('#tphExportRowsJson')?.value ?? '';

    const variables = {};
    formEl.querySelectorAll('[data-tph-var-name]').forEach((input) => {
        const name = input.getAttribute('data-tph-var-name');
        if (name) {
            variables[name] = input.value;
        }
    });
    ef.variables = variables;

    let rows;
    if (ef.rowsJson.trim()) {
        try {
            const parsed = JSON.parse(ef.rowsJson);
            if (!Array.isArray(parsed)) {
                throw new Error(t('Dữ liệu Rows phải là một mảng JSON ([{...}]).', 'Rows JSON must be a JSON array ([{...}]).'));
            }
            rows = parsed;
        } catch (parseErr) {
            ef.error = parseErr?.message || 'Invalid Rows JSON.';
            renderMainView();
            return;
        }
    }

    ef.exporting = true;
    ef.error = '';
    renderMainView();

    try {
        const payload = {
            project_id: effectiveProjectId(),
            title: ef.title,
            variables,
            markdown_content: ef.markdownContent,
            output_format: ef.outputFormat
        };
        if (rows) payload.rows = rows;

        const res = await PBWorkbench.apiFetch(`/templates/${encodeURIComponent(tpl.id)}/render-export`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        });
        const effExt = extensionForFormat(ef.outputFormat === 'native' ? tpl.format_type : ef.outputFormat);
        const fallback = `${slugifyTemplateKey(ef.title || tpl.template_key) || 'rendered'}${effExt}`;
        const fname = await downloadResponseBlob(res, fallback);
        PBWorkbench.showToast(t(`Đã xuất thử tệp ${fname}.`, `Test export downloaded: ${fname}`), 'success', 3000);
    } catch (err) {
        ef.error = err?.message || t('Xuất thử template thất bại.', 'Test render/export failed.');
        PBWorkbench.showToast(ef.error, 'error');
    } finally {
        ef.exporting = false;
        renderMainView();
    }
}

// =========================================================================
// Rendering Helpers
// =========================================================================

function renderSchemaSectionsHtml(schema, variables = [], warnings = []) {
    const safeSchema = (schema && typeof schema === 'object') ? schema : {};
    const headings = Array.isArray(safeSchema.headings) ? safeSchema.headings : [];
    const sheets = Array.isArray(safeSchema.sheets) ? safeSchema.sheets : [];
    const tables = Array.isArray(safeSchema.tables) ? safeSchema.tables : [];
    const schemaVars = Array.isArray(safeSchema.variables) ? safeSchema.variables : [];
    const allVars = Array.from(new Set([...(Array.isArray(variables) ? variables : []), ...schemaVars].filter(Boolean)));
    const safeWarnings = Array.isArray(warnings) ? warnings : [];

    return `
        <div class="tph-schema-blocks">
            ${safeWarnings.length > 0 ? `
                <div class="alert-banner alert-warning tph-warnings-box" role="status">
                    <div class="alert-banner-body">
                        <i class="fa-solid fa-triangle-exclamation" aria-hidden="true"></i>
                        <div>
                            <strong>${esc(t('Cảnh báo trích xuất:', 'Extraction Warnings:'))}</strong>
                            <ul class="tph-warning-list">
                                ${safeWarnings.map((w) => `<li>${esc(w)}</li>`).join('')}
                            </ul>
                        </div>
                    </div>
                </div>
            ` : ''}

            <div class="tph-schema-section">
                <h5><i class="fa-solid fa-code" aria-hidden="true"></i> ${esc(t('Biến phát hiện ({{variables}})', 'Detected {{variables}}'))} (${esc(allVars.length)})</h5>
                ${allVars.length > 0 ? `
                    <div class="tph-chip-row">
                        ${allVars.map((v) => `<span class="dh-ver-chip code-font">{{${esc(v)}}}</span>`).join('')}
                    </div>
                ` : `<p class="field-hint">${esc(t('Không phát hiện biến {{variable}} nào.', 'No {{variable}} placeholders detected.'))}</p>`}
            </div>

            ${headings.length > 0 ? `
                <div class="tph-schema-section">
                    <h5><i class="fa-solid fa-heading" aria-hidden="true"></i> ${esc(t('Cấu trúc tiêu đề / Mục', 'Headings & Sections'))} (${esc(headings.length)})</h5>
                    <ul class="tph-heading-list">
                        ${headings.map((h) => {
                            const lvl = Math.max(1, Math.min(6, Number(h.level || 1)));
                            return `
                                <li class="tph-heading-item tph-h-lvl-${esc(lvl)}">
                                    <span class="status-tag muted">H${esc(lvl)}</span>
                                    <span>${esc(h.text || h.section_key || '')}</span>
                                    ${h.placeholder ? `<code class="code-font field-hint">${esc(h.placeholder)}</code>` : ''}
                                </li>
                            `;
                        }).join('')}
                    </ul>
                </div>
            ` : ''}

            ${sheets.length > 0 ? `
                <div class="tph-schema-section">
                    <h5><i class="fa-solid fa-table" aria-hidden="true"></i> ${esc(t('Sheet & Cột Excel', 'Spreadsheet Sheets & Columns'))} (${esc(sheets.length)})</h5>
                    ${sheets.map((sh) => {
                        const cols = Array.isArray(sh.columns) ? sh.columns : [];
                        const merges = Array.isArray(sh.merged_ranges) ? sh.merged_ranges : [];
                        return `
                            <div class="tph-sheet-card">
                                <div class="tph-sheet-meta">
                                    <strong>${esc(sh.name || 'Sheet1')}</strong>
                                    <span class="status-tag muted">${esc(t('Dòng tiêu đề', 'Header Row'))}: ${esc(sh.header_row_index ?? 1)}</span>
                                    <span class="status-tag muted">${esc(t('Dòng dữ liệu', 'Data Start'))}: ${esc(sh.data_start_row ?? 2)}</span>
                                    ${sh.has_formulas ? `<span class="status-tag info">${esc(t('Có công thức', 'Has Formulas'))}</span>` : ''}
                                    ${merges.length > 0 ? `<span class="status-tag muted">${esc(merges.length)} merged</span>` : ''}
                                </div>
                                ${cols.length > 0 ? `
                                    <div class="tph-table-scroll">
                                        <table class="tph-mini-table">
                                            <thead>
                                                <tr>
                                                    <th>${esc(t('Cột', 'Col'))}</th>
                                                    <th>${esc(t('Tiêu đề gốc', 'Header'))}</th>
                                                    <th>${esc(t('Ánh xạ chuẩn', 'Canonical Field'))}</th>
                                                    <th>${esc(t('Rộng', 'Width'))}</th>
                                                </tr>
                                            </thead>
                                            <tbody>
                                                ${cols.map((c) => `
                                                    <tr>
                                                        <td class="code-font">${esc(c.col_letter || c.col_index || '')}</td>
                                                        <td>${esc(c.header || '')}</td>
                                                        <td>${c.canonical_field ? `<span class="status-tag info code-font">${esc(c.canonical_field)}</span>` : '<span class="field-hint">—</span>'}</td>
                                                        <td class="code-font">${c.width ? esc(Number(c.width).toFixed(1)) : '—'}</td>
                                                    </tr>
                                                `).join('')}
                                            </tbody>
                                        </table>
                                    </div>
                                ` : ''}
                            </div>
                        `;
                    }).join('')}
                </div>
            ` : ''}

            ${tables.length > 0 ? `
                <div class="tph-schema-section">
                    <h5><i class="fa-solid fa-table-columns" aria-hidden="true"></i> ${esc(t('Bảng cấu trúc', 'Extracted Tables'))} (${esc(tables.length)})</h5>
                    ${tables.map((tb, idx) => {
                        const headers = Array.isArray(tb.headers) ? tb.headers : [];
                        const canon = Array.isArray(tb.canonical_fields) ? tb.canonical_fields : [];
                        return `
                            <div class="tph-sheet-card">
                                <div class="tph-sheet-meta">
                                    <strong>${esc(t('Bảng', 'Table'))} #${esc((tb.table_index ?? idx) + 1)}</strong>
                                    <span class="status-tag muted">${esc(headers.length)} ${esc(t('cột', 'columns'))}</span>
                                </div>
                                <div class="tph-table-scroll">
                                    <table class="tph-mini-table">
                                        <thead>
                                            <tr>
                                                <th>#</th>
                                                <th>${esc(t('Tiêu đề cột', 'Column Header'))}</th>
                                                <th>${esc(t('Ánh xạ chuẩn', 'Canonical Field'))}</th>
                                            </tr>
                                        </thead>
                                        <tbody>
                                            ${headers.map((hdr, cIdx) => `
                                                <tr>
                                                    <td class="code-font">${esc(cIdx + 1)}</td>
                                                    <td>${esc(hdr)}</td>
                                                    <td>${canon[cIdx] ? `<span class="status-tag info code-font">${esc(canon[cIdx])}</span>` : '<span class="field-hint">—</span>'}</td>
                                                </tr>
                                            `).join('')}
                                        </tbody>
                                    </table>
                                </div>
                            </div>
                        `;
                    }).join('')}
                </div>
            ` : ''}

            ${headings.length === 0 && sheets.length === 0 && tables.length === 0 ? `
                <p class="field-hint">${esc(t('Chưa có mục hoặc bảng cấu trúc nào được trích xuất.', 'No headings, sheets, or tables extracted yet.'))}</p>
            ` : ''}
        </div>
    `;
}

function renderTemplateActionButtonsHtml(tpl, compact = false) {
    const busy = state.busyActionId === tpl.id;
    const allowWrite = canWriteTemplates();
    const allowEdit = canEditTemplate(tpl);
    const allowDelete = canDeleteTemplate(tpl);
    const allowDefault = canSetDefaultTemplate(tpl);
    const btnCls = compact ? 'btn btn-secondary btn-sm tph-icon-btn' : 'btn btn-secondary btn-sm';

    return `
        <div class="tph-card-actions">
            <button type="button" class="${btnCls}" data-tph-action="preview" data-template-id="${esc(tpl.id)}" title="${esc(t('Xem Schema', 'Preview Schema'))}">
                <i class="fa-solid fa-eye" aria-hidden="true"></i>${compact ? '' : ` ${esc(t('Schema', 'Schema'))}`}
            </button>
            <button type="button" class="${btnCls}" data-tph-action="test-export" data-template-id="${esc(tpl.id)}" title="${esc(t('Xuất thử', 'Test Render / Export'))}">
                <i class="fa-solid fa-file-export" aria-hidden="true"></i>${compact ? '' : ` ${esc(t('Xuất thử', 'Test Export'))}`}
            </button>
            <button type="button" class="${btnCls}" data-tph-action="download" data-template-id="${esc(tpl.id)}" ${busy ? 'disabled' : ''} title="${esc(t('Tải tệp gốc', 'Download Original'))}">
                <i class="fa-solid fa-download" aria-hidden="true"></i>${compact ? '' : ` ${esc(t('Tải về', 'Download'))}`}
            </button>
            ${allowWrite ? `
                <button type="button" class="${btnCls}" data-tph-action="open-clone" data-template-id="${esc(tpl.id)}" ${busy ? 'disabled' : ''} title="${esc(t('Nhân bản vào dự án', 'Clone to Project'))}">
                    <i class="fa-regular fa-clone" aria-hidden="true"></i>${compact ? '' : ` ${esc(t('Nhân bản', 'Clone'))}`}
                </button>
            ` : ''}
            ${allowDefault && !tpl.is_default ? `
                <button type="button" class="${btnCls}" data-tph-action="set-default" data-template-id="${esc(tpl.id)}" ${busy ? 'disabled' : ''} title="${esc(t('Đặt làm mặc định', 'Set Default'))}">
                    <i class="fa-solid fa-star" aria-hidden="true"></i>${compact ? '' : ` ${esc(t('Mặc định', 'Set Default'))}`}
                </button>
            ` : ''}
            ${allowEdit ? `
                <button type="button" class="${btnCls}" data-tph-action="open-edit" data-template-id="${esc(tpl.id)}" ${busy ? 'disabled' : ''} title="${esc(t('Chỉnh sửa', 'Edit Template'))}">
                    <i class="fa-solid fa-pen" aria-hidden="true"></i>${compact ? '' : ` ${esc(t('Sửa', 'Edit'))}`}
                </button>
            ` : ''}
            ${allowDelete ? `
                <button type="button" class="${btnCls} tph-btn-danger" data-tph-action="delete" data-template-id="${esc(tpl.id)}" ${busy ? 'disabled' : ''} title="${esc(t('Xóa template', 'Delete Template'))}">
                    <i class="fa-solid fa-trash" aria-hidden="true"></i>${compact ? '' : ` ${esc(t('Xóa', 'Delete'))}`}
                </button>
            ` : ''}
        </div>
    `;
}

function renderTemplateBadgesHtml(tpl) {
    return `
        <div class="tph-badge-row">
            <span class="tph-format-badge ${formatBadgeClass(tpl.format_type)}">${esc(formatBadgeLabel(tpl.format_type))}</span>
            <span class="status-tag muted">${esc(categoryLabel(tpl.category || tpl.target_persona))}</span>
            <span class="dh-role-pill">${esc(tpl.doc_role || 'spec')}</span>
            <span class="dh-ver-chip code-font">v${esc(tpl.version || 1)}</span>
            ${tpl.is_default ? `<span class="status-tag success tph-default-badge"><i class="fa-solid fa-star" aria-hidden="true"></i> ${esc(t('Mặc định', 'Default'))}</span>` : ''}
            ${tpl.is_builtin ? `<span class="status-tag info tph-builtin-badge">${esc(t('Hệ thống', 'Built-in'))}</span>` : `<span class="status-tag muted">${esc(tpl.project_id === '__global__' ? 'Global' : t('Dự án', 'Project'))}</span>`}
        </div>
    `;
}

function renderSchemaSummaryLine(tpl) {
    const ss = tpl?.schema_summary || {};
    const parts = [];
    if (ss.heading_count) parts.push(`${ss.heading_count} ${t('mục', 'headings')}`);
    if (ss.sheet_count) parts.push(`${ss.sheet_count} ${t('sheet', 'sheets')}`);
    if (ss.column_count) parts.push(`${ss.column_count} ${t('cột', 'cols')}`);
    if (ss.table_count) parts.push(`${ss.table_count} ${t('bảng', 'tables')}`);
    const varCount = Array.isArray(tpl.variables) ? tpl.variables.length : (ss.variable_count || 0);
    if (varCount) parts.push(`${varCount} {{vars}}`);
    if (tpl.file_size_bytes > 0) parts.push(formatBytes(tpl.file_size_bytes));
    return parts.join(' · ');
}

function renderCardsViewHtml() {
    return `
        <div class="tph-grid">
            ${state.templates.map((tpl) => {
                const selected = state.inspector.open && state.inspector.template?.id === tpl.id;
                const tags = Array.isArray(tpl.tags) ? tpl.tags : [];
                const summaryLine = renderSchemaSummaryLine(tpl);
                return `
                    <article class="card tph-card${selected ? ' is-selected' : ''}" data-template-card="${esc(tpl.id)}">
                        <div class="tph-card-head">
                            <div class="tph-card-title-wrap">
                                <h4 class="tph-card-title">${esc(tpl.title || tpl.template_key)}</h4>
                                <div class="code-font field-hint tph-card-key">${esc(tpl.template_key)}${tpl.original_filename ? ` · ${esc(tpl.original_filename)}` : ''}</div>
                            </div>
                        </div>
                        ${renderTemplateBadgesHtml(tpl)}
                        ${tpl.description ? `<p class="tph-card-desc">${esc(tpl.description)}</p>` : ''}
                        ${summaryLine ? `<div class="field-hint tph-card-meta">${esc(summaryLine)}</div>` : ''}
                        ${tags.length > 0 ? `
                            <div class="tph-tag-list">
                                ${tags.slice(0, 6).map((tag) => `<span class="tph-tag-chip">#${esc(tag)}</span>`).join('')}
                            </div>
                        ` : ''}
                        ${renderTemplateActionButtonsHtml(tpl, false)}
                    </article>
                `;
            }).join('')}
        </div>
    `;
}

function renderTableViewHtml() {
    return `
        <div class="card tph-table-wrap">
            <table class="tph-table">
                <thead>
                    <tr>
                        <th>${esc(t('Template', 'Template'))}</th>
                        <th>${esc(t('Định dạng', 'Format'))}</th>
                        <th>${esc(t('Vai trò / Loại', 'Role / Doc Role'))}</th>
                        <th>${esc(t('Phiên bản & Trạng thái', 'Version & Status'))}</th>
                        <th>${esc(t('Thẻ', 'Tags'))}</th>
                        <th>${esc(t('Thao tác', 'Actions'))}</th>
                    </tr>
                </thead>
                <tbody>
                    ${state.templates.map((tpl) => {
                        const selected = state.inspector.open && state.inspector.template?.id === tpl.id;
                        const tags = Array.isArray(tpl.tags) ? tpl.tags : [];
                        return `
                            <tr class="${selected ? 'is-selected' : ''}">
                                <td>
                                    <div style="font-weight:600;">${esc(tpl.title || tpl.template_key)}</div>
                                    <div class="code-font field-hint">${esc(tpl.template_key)}</div>
                                </td>
                                <td><span class="tph-format-badge ${formatBadgeClass(tpl.format_type)}">${esc(formatBadgeLabel(tpl.format_type))}</span></td>
                                <td>
                                    <span class="status-tag muted">${esc(categoryLabel(tpl.category || tpl.target_persona))}</span>
                                    <span class="dh-role-pill">${esc(tpl.doc_role || 'spec')}</span>
                                </td>
                                <td>
                                    <span class="dh-ver-chip code-font">v${esc(tpl.version || 1)}</span>
                                    ${tpl.is_default ? `<span class="status-tag success">${esc(t('Mặc định', 'Default'))}</span>` : ''}
                                    ${tpl.is_builtin ? `<span class="status-tag info">${esc(t('Hệ thống', 'Built-in'))}</span>` : ''}
                                </td>
                                <td>
                                    ${tags.length > 0 ? tags.slice(0, 4).map((tag) => `<span class="tph-tag-chip">#${esc(tag)}</span>`).join(' ') : '<span class="field-hint">—</span>'}
                                </td>
                                <td>${renderTemplateActionButtonsHtml(tpl, true)}</td>
                            </tr>
                        `;
                    }).join('')}
                </tbody>
            </table>
        </div>
    `;
}

function renderInspectorDrawerHtml() {
    if (!state.inspector.open) return '';
    const ins = state.inspector;
    const tpl = ins.template;

    if (ins.loading) {
        return `
            <aside class="card tph-inspector" aria-label="Schema Inspector">
                <div class="tph-inspector-head">
                    <h4><i class="fa-solid fa-magnifying-glass-chart" aria-hidden="true"></i> ${esc(t('Trình kiểm tra Schema', 'Schema Inspector'))}</h4>
                    <button type="button" class="btn btn-secondary btn-sm" data-tph-action="close-inspector" aria-label="Close">
                        <i class="fa-solid fa-xmark" aria-hidden="true"></i>
                    </button>
                </div>
                <div class="loader"><i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> ${esc(t('Đang tải chi tiết template...', 'Loading template schema...'))}</div>
            </aside>
        `;
    }

    if (ins.error || !tpl) {
        return `
            <aside class="card tph-inspector" aria-label="Schema Inspector">
                <div class="tph-inspector-head">
                    <h4>${esc(t('Trình kiểm tra Schema', 'Schema Inspector'))}</h4>
                    <button type="button" class="btn btn-secondary btn-sm" data-tph-action="close-inspector" aria-label="Close">
                        <i class="fa-solid fa-xmark" aria-hidden="true"></i>
                    </button>
                </div>
                <div class="alert-banner alert-warning">
                    <div class="alert-banner-body">
                        <i class="fa-solid fa-triangle-exclamation" aria-hidden="true"></i>
                        <div>${esc(ins.error || t('Không tìm thấy template.', 'Template not found.'))}</div>
                    </div>
                </div>
            </aside>
        `;
    }

    const ef = ins.exportForm;
    const varNames = Object.keys(ef.variables || {});
    const previewSource = tpl.sample_preview_md || tpl.markdown_template || '';

    return `
        <aside class="card tph-inspector" aria-label="Schema Inspector">
            <div class="tph-inspector-head">
                <div>
                    <h4>${esc(tpl.title || tpl.template_key)}</h4>
                    <div class="code-font field-hint">${esc(tpl.template_key)}${tpl.original_filename ? ` · ${esc(tpl.original_filename)}` : ''}</div>
                </div>
                <button type="button" class="btn btn-secondary btn-sm" data-tph-action="close-inspector" aria-label="Close">
                    <i class="fa-solid fa-xmark" aria-hidden="true"></i>
                </button>
            </div>

            ${renderTemplateBadgesHtml(tpl)}

            <div class="tph-inspector-tabs" role="tablist">
                <button type="button" role="tab" aria-selected="${ins.activeTab === 'schema' ? 'true' : 'false'}"
                    class="btn btn-sm ${ins.activeTab === 'schema' ? 'btn-primary' : 'btn-secondary'}"
                    data-tph-action="inspector-tab" data-tab="schema">
                    <i class="fa-solid fa-sitemap" aria-hidden="true"></i> ${esc(t('Schema', 'Schema'))}
                </button>
                <button type="button" role="tab" aria-selected="${ins.activeTab === 'preview' ? 'true' : 'false'}"
                    class="btn btn-sm ${ins.activeTab === 'preview' ? 'btn-primary' : 'btn-secondary'}"
                    data-tph-action="inspector-tab" data-tab="preview">
                    <i class="fa-solid fa-file-lines" aria-hidden="true"></i> ${esc(t('Xem mẫu', 'Sample Preview'))}
                </button>
                <button type="button" role="tab" aria-selected="${ins.activeTab === 'export' ? 'true' : 'false'}"
                    class="btn btn-sm ${ins.activeTab === 'export' ? 'btn-primary' : 'btn-secondary'}"
                    data-tph-action="inspector-tab" data-tab="export">
                    <i class="fa-solid fa-file-export" aria-hidden="true"></i> ${esc(t('Xuất thử', 'Test Export'))}
                </button>
            </div>

            <div class="tph-inspector-body">
                ${ins.activeTab === 'schema' ? renderSchemaSectionsHtml(tpl.schema_json, tpl.variables, ins.warnings) : ''}

                ${ins.activeTab === 'preview' ? `
                    <div class="tph-preview-pane">
                        <div class="tph-preview-toolbar">
                            <span class="field-hint">${esc(t('Xem trước cấu trúc mẫu (sample_preview_md)', 'Extracted sample preview'))}</span>
                            <button type="button" class="btn btn-secondary btn-sm" data-tph-action="toggle-preview-raw">
                                ${esc(ins.previewRaw ? t('Xem định dạng', 'Rendered') : t('Xem thô', 'Raw'))}
                            </button>
                        </div>
                        ${previewSource
                            ? (ins.previewRaw
                                ? `<pre class="tph-code-pre"><code>${esc(previewSource)}</code></pre>`
                                : `<div class="dh-markdown-body tph-md-preview">${PBWorkbench.renderSafeMarkdown(previewSource)}</div>`)
                            : `<p class="field-hint">${esc(t('Không có nội dung xem trước.', 'No preview available.'))}</p>`
                        }
                    </div>
                ` : ''}

                ${ins.activeTab === 'export' ? `
                    <form id="tphTestExportForm" class="stack-form tph-export-form">
                        ${ef.error ? `
                            <div class="alert-banner alert-warning">
                                <div class="alert-banner-body">
                                    <i class="fa-solid fa-triangle-exclamation" aria-hidden="true"></i>
                                    <div>${esc(ef.error)}</div>
                                </div>
                            </div>
                        ` : ''}

                        <div class="ai-settings-row">
                            <div class="form-group">
                                <label for="tphExportTitle">${esc(t('Tiêu đề tệp xuất', 'Export Title'))}</label>
                                <input type="text" id="tphExportTitle" value="${esc(ef.title || '')}" placeholder="Sample Export">
                            </div>
                            <div class="form-group">
                                <label for="tphExportFormat">${esc(t('Định dạng xuất', 'Output Format'))}</label>
                                <select id="tphExportFormat">
                                    <option value="native"${ef.outputFormat === 'native' ? ' selected' : ''}>${esc(t('Gốc', 'Native'))} (${esc(formatBadgeLabel(tpl.format_type))})</option>
                                    <option value="docx"${ef.outputFormat === 'docx' ? ' selected' : ''}>DOCX</option>
                                    <option value="xlsx"${ef.outputFormat === 'xlsx' ? ' selected' : ''}>XLSX</option>
                                    <option value="md"${ef.outputFormat === 'md' ? ' selected' : ''}>Markdown (.md)</option>
                                    <option value="csv"${ef.outputFormat === 'csv' ? ' selected' : ''}>CSV</option>
                                </select>
                            </div>
                        </div>

                        ${varNames.length > 0 ? `
                            <div class="tph-vars-form">
                                <div class="field-hint" style="font-weight:600;margin-bottom:0.35rem;">${esc(t('Giá trị biến mẫu ({{variables}})', 'Template Variables'))}</div>
                                <div class="tph-vars-grid">
                                    ${varNames.map((vn) => `
                                        <div class="form-group">
                                            <label class="code-font">{{${esc(vn)}}}</label>
                                            <input type="text" data-tph-var-name="${esc(vn)}" value="${esc(ef.variables[vn] ?? '')}">
                                        </div>
                                    `).join('')}
                                </div>
                            </div>
                        ` : ''}

                        <div class="form-group">
                            <label for="tphExportMarkdown">${esc(t('Nội dung Markdown (dùng cho DOCX / MD)', 'Markdown Content (for DOCX / MD)'))}</label>
                            <textarea id="tphExportMarkdown" rows="4">${esc(ef.markdownContent || '')}</textarea>
                        </div>

                        <div class="form-group">
                            <label for="tphExportRowsJson">${esc(t('Dữ liệu dòng bảng JSON (tùy chọn cho XLSX / CSV / bảng DOCX)', 'Table Rows JSON (optional for XLSX / CSV / DOCX tables)'))}</label>
                            <textarea id="tphExportRowsJson" class="code-font" rows="5" placeholder='[{"case_id":"TC-01","title":"Login works"}]'>${esc(ef.rowsJson || '')}</textarea>
                        </div>

                        <div class="form-actions-end">
                            <button type="submit" class="btn btn-primary btn-sm" ${ef.exporting ? 'disabled' : ''}>
                                <i class="fa-solid ${ef.exporting ? 'fa-spinner fa-spin' : 'fa-download'}" aria-hidden="true"></i>
                                ${esc(ef.exporting ? t('Đang xuất...', 'Rendering...') : t('Render & Tải xuống', 'Render & Download'))}
                            </button>
                        </div>
                    </form>
                ` : ''}
            </div>
        </aside>
    `;
}

function renderStarterSampleButtonsHtml() {
    const samples = getStarterSamples();
    const busyAny = Boolean(state.downloadingSampleKind);
    return `
        <div class="tph-starter-btn-row" style="display:flex;flex-wrap:wrap;gap:0.4rem;align-items:center;">
            ${samples.map((sample) => {
                const isDownloading = state.downloadingSampleKind === sample.kind;
                const label = t(sample.shortVi || sample.title || sample.kind, sample.shortEn || sample.title || sample.kind);
                const tooltip = `${sample.title || label}${sample.filename ? ` (${sample.filename})` : ''}${sample.description ? ` — ${sample.description}` : ''}`;
                const iconCls = isDownloading ? 'fa-spinner fa-spin' : (sample.icon || iconForSampleFormat(sample.format_type));
                return `
                    <button type="button"
                        class="btn btn-secondary btn-sm tph-starter-btn"
                        data-tph-action="download-sample"
                        data-sample-kind="${esc(sample.kind)}"
                        title="${esc(tooltip)}"
                        ${busyAny ? 'disabled' : ''}
                        style="display:inline-flex;align-items:center;gap:0.35rem;">
                        <i class="fa-solid ${esc(iconCls)}" aria-hidden="true"></i>
                        <span>${esc(label)}</span>
                        <i class="fa-solid fa-download" aria-hidden="true" style="opacity:0.65;font-size:0.75em;"></i>
                    </button>
                `;
            }).join('')}
        </div>
    `;
}

function renderUploadModalStarterSamplesHtml() {
    return `
        <div class="tph-upload-starter-box" style="display:flex;flex-direction:column;gap:0.45rem;padding:0.7rem 0.85rem;border:1px solid var(--border-subtle);border-radius:var(--radius-md);background:var(--bg-canvas);">
            <div style="display:flex;align-items:center;gap:0.45rem;font-size:0.82rem;color:var(--text-primary);font-weight:600;">
                <i class="fa-solid fa-wand-magic-sparkles" aria-hidden="true" style="color:var(--brand);"></i>
                <span>${esc(t(
                    'Chưa có mẫu chuẩn? Tải file mẫu khởi tạo để sửa logo/cột rồi upload lại:',
                    'Need a starter template? Download a corporate starter file to customize logo/columns, then upload it back:'
                ))}</span>
            </div>
            ${renderStarterSampleButtonsHtml()}
        </div>
    `;
}

function renderMainStarterSamplesBarHtml() {
    const samples = getStarterSamples();
    const isOpen = Boolean(state.starterBarOpen);
    return `
        <section class="card tph-starter-bar" aria-label="${esc(t('Tải mẫu khởi tạo (Starter Samples)', 'Starter Samples'))}" style="padding:0.65rem 0.9rem;margin-bottom:0.85rem;display:flex;flex-direction:column;gap:0.5rem;">
            <div style="display:flex;align-items:center;justify-content:space-between;gap:0.6rem;flex-wrap:wrap;">
                <div style="display:flex;align-items:center;gap:0.5rem;flex-wrap:wrap;">
                    <i class="fa-solid fa-box-archive" aria-hidden="true" style="color:var(--brand);"></i>
                    <strong style="font-size:0.86rem;">${esc(t('Tải mẫu khởi tạo (Starter Samples)', 'Starter Samples (1-Click Download)'))}</strong>
                    <span class="status-tag muted">${esc(samples.length)} ${esc(t('mẫu chuẩn', 'files'))}</span>
                    <span class="field-hint" style="font-size:0.78rem;">${esc(t('Tải nhanh mẫu doanh nghiệp .docx / .xlsx / .md để tùy biến logo, cột rồi tải lên lại.', 'Grab ready-to-edit corporate .docx / .xlsx / .md templates in 1 click.'))}</span>
                </div>
                <button type="button"
                    class="btn btn-secondary btn-sm"
                    data-tph-action="toggle-starter-bar"
                    aria-expanded="${isOpen ? 'true' : 'false'}"
                    aria-controls="tphStarterSamplesBody">
                    <i class="fa-solid ${isOpen ? 'fa-chevron-up' : 'fa-chevron-down'}" aria-hidden="true"></i>
                    ${esc(isOpen ? t('Thu gọn', 'Hide') : t('Hiện mẫu', 'Show'))}
                </button>
            </div>
            <div id="tphStarterSamplesBody"${isOpen ? '' : ' hidden'}>
                ${renderStarterSampleButtonsHtml()}
            </div>
        </section>
    `;
}

function renderModalHtml() {
    const m = state.modal;
    if (!m.type) return '';

    if (m.type === 'upload') {
        const f = m.form || {};
        const isXlsx = String(f.fileName || '').toLowerCase().endsWith('.xlsx');
        const res = m.uploadResult;
        return `
            <div class="tph-modal-backdrop" data-tph-modal-backdrop="true" role="dialog" aria-modal="true" aria-labelledby="tphUploadModalTitle">
                <div class="card tph-modal">
                    <div class="tph-modal-head">
                        <h3 id="tphUploadModalTitle"><i class="fa-solid fa-cloud-arrow-up" aria-hidden="true"></i> ${esc(t('Tải lên Template (.docx, .xlsx, .md, .txt, .csv)', 'Upload Template (.docx, .xlsx, .md, .txt, .csv)'))}</h3>
                        <button type="button" class="btn btn-secondary btn-sm" data-tph-action="close-modal" aria-label="Close">
                            <i class="fa-solid fa-xmark" aria-hidden="true"></i>
                        </button>
                    </div>

                    ${res ? `
                        <div class="tph-upload-result">
                            <div class="alert-banner" style="background:var(--success-tint);border-left:3px solid var(--success);">
                                <div class="alert-banner-body">
                                    <i class="fa-solid fa-circle-check" style="color:var(--success);" aria-hidden="true"></i>
                                    <div>
                                        <strong>${esc(res.template?.title || '')}</strong>
                                        (<code class="code-font">${esc(res.template?.template_key || '')}</code> · v${esc(res.template?.version || 1)})
                                        ${esc(t('đã được tải lên và trích xuất schema.', 'uploaded and schema extracted.'))}
                                    </div>
                                </div>
                            </div>

                            ${renderSchemaSectionsHtml(res.schema_json, res.template?.variables || [], res.warnings || [])}

                            ${res.sample_preview_md ? `
                                <details class="tph-upload-preview-details">
                                    <summary>${esc(t('Xem trước sample_preview_md', 'View Extracted Sample Preview'))}</summary>
                                    <div class="dh-markdown-body tph-md-preview">${PBWorkbench.renderSafeMarkdown(res.sample_preview_md)}</div>
                                </details>
                            ` : ''}

                            <div class="form-actions-end" style="margin-top:0.85rem;gap:0.5rem;">
                                <button type="button" class="btn btn-secondary btn-sm" data-tph-action="close-modal">${esc(t('Đóng', 'Done'))}</button>
                                ${res.template?.id ? `
                                    <button type="button" class="btn btn-primary btn-sm" data-tph-action="inspect-uploaded" data-template-id="${esc(res.template.id)}">
                                        <i class="fa-solid fa-magnifying-glass-chart" aria-hidden="true"></i> ${esc(t('Mở trong Inspector', 'Open in Inspector'))}
                                    </button>
                                ` : ''}
                            </div>
                        </div>
                    ` : `
                        <form id="tphUploadForm" class="stack-form">
                            ${m.error ? `
                                <div class="alert-banner alert-warning">
                                    <div class="alert-banner-body">
                                        <i class="fa-solid fa-triangle-exclamation" aria-hidden="true"></i>
                                        <div>${esc(m.error)}</div>
                                    </div>
                                </div>
                            ` : ''}

                            ${renderUploadModalStarterSamplesHtml()}

                            <div class="tph-dropzone" id="tphDropzone">
                                <input type="file" id="tphUploadFileInput" accept=".docx,.xlsx,.md,.txt,.csv" class="tph-file-input">
                                <div class="tph-dropzone-content">
                                    <i class="fa-solid fa-file-arrow-up" aria-hidden="true"></i>
                                    <div>
                                        <strong>${esc(f.fileName || t('Chọn hoặc kéo thả tệp template vào đây', 'Choose or drag & drop a template file'))}</strong>
                                        <div class="field-hint">${esc(t('Hỗ trợ: .docx, .xlsx, .md, .txt, .csv (chặn macro VBA)', 'Accepted: .docx, .xlsx, .md, .txt, .csv (VBA macros blocked)'))}</div>
                                    </div>
                                </div>
                            </div>

                            <div class="ai-settings-row">
                                <div class="form-group">
                                    <label for="tphUploadTitle">${esc(t('Tiêu đề Template', 'Template Title'))}</label>
                                    <input type="text" id="tphUploadTitle" value="${esc(f.title || '')}" placeholder="e.g. Enterprise QC Test Case Matrix" required>
                                </div>
                                <div class="form-group">
                                    <label for="tphUploadKey">${esc(t('Mã template_key (tùy chọn)', 'template_key (optional)'))}</label>
                                    <input type="text" id="tphUploadKey" class="code-font" value="${esc(f.template_key || '')}" placeholder="e.g. enterprise_qc_matrix">
                                </div>
                            </div>

                            <div class="ai-settings-row">
                                <div class="form-group">
                                    <label for="tphUploadCategory">${esc(t('Danh mục (Category)', 'Category'))}</label>
                                    <select id="tphUploadCategory">
                                        ${CATEGORY_OPTIONS.filter((c) => c.value !== 'all').map((c) => `
                                            <option value="${esc(c.value)}"${f.category === c.value ? ' selected' : ''}>${esc(t(c.vi, c.en))}</option>
                                        `).join('')}
                                    </select>
                                </div>
                                <div class="form-group">
                                    <label for="tphUploadPersona">${esc(t('Vai trò đích (Target Persona)', 'Target Persona'))}</label>
                                    <select id="tphUploadPersona">
                                        ${PERSONA_OPTIONS.map((p) => `
                                            <option value="${esc(p.value)}"${f.target_persona === p.value ? ' selected' : ''}>${esc(p.label)}</option>
                                        `).join('')}
                                    </select>
                                </div>
                                <div class="form-group">
                                    <label for="tphUploadDocRole">${esc(t('Loại tài liệu (doc_role)', 'Doc Role'))}</label>
                                    <input type="text" id="tphUploadDocRole" list="tphDocRoleList" value="${esc(f.doc_role || 'spec')}" placeholder="spec / test_plan / prd">
                                </div>
                            </div>

                            <div class="form-group">
                                <label for="tphUploadDesc">${esc(t('Mô tả', 'Description'))}</label>
                                <input type="text" id="tphUploadDesc" value="${esc(f.description || '')}" placeholder="${esc(t('Mô tả ngắn về mục đích và cấu trúc template...', 'Short description of when to use this template...'))}">
                            </div>

                            <div class="ai-settings-row">
                                <div class="form-group">
                                    <label for="tphUploadTags">${esc(t('Thẻ (phân tách bởi dấu phẩy)', 'Tags (comma-separated)'))}</label>
                                    <input type="text" id="tphUploadTags" value="${esc(f.tags || '')}" placeholder="qc, uat, enterprise">
                                </div>
                                ${isAdminAccount() ? `
                                    <div class="form-group">
                                        <label for="tphUploadScope">${esc(t('Phạm vi lưu trữ', 'Scope'))}</label>
                                        <select id="tphUploadScope">
                                            <option value="project"${f.scope !== '__global__' ? ' selected' : ''}>${esc(t('Dự án hiện tại', 'Current Project'))} (${esc(effectiveProjectId())})</option>
                                            <option value="__global__"${f.scope === '__global__' ? ' selected' : ''}>__global__ (Admin)</option>
                                        </select>
                                    </div>
                                ` : ''}
                            </div>

                            <div class="tph-excel-opts${isXlsx ? ' is-highlighted' : ''}">
                                <div class="field-hint" style="font-weight:600;margin-bottom:0.35rem;">
                                    <i class="fa-solid fa-file-excel" aria-hidden="true"></i> ${esc(t('Tùy chọn Excel (tùy chọn cho tệp .xlsx)', 'Excel Options (optional for .xlsx)'))}
                                </div>
                                <div class="ai-settings-row">
                                    <div class="form-group">
                                        <label for="tphUploadSheetName">${esc(t('Tên Sheet (sheet_name)', 'Sheet Name'))}</label>
                                        <input type="text" id="tphUploadSheetName" value="${esc(f.sheet_name || '')}" placeholder="${esc(t('Tự động phát hiện nếu để trống', 'Auto-detect if blank'))}">
                                    </div>
                                    <div class="form-group">
                                        <label for="tphUploadHeaderRow">${esc(t('Dòng tiêu đề (header_row >= 1)', 'Header Row (>= 1)'))}</label>
                                        <input type="number" id="tphUploadHeaderRow" min="1" step="1" value="${esc(f.header_row || '')}" placeholder="${esc(t('Tự động quét 15 dòng đầu', 'Auto-scan top 15 rows'))}">
                                    </div>
                                </div>
                            </div>

                            <label class="checkbox-row" for="tphUploadIsDefault">
                                <input type="checkbox" id="tphUploadIsDefault" ${f.is_default ? 'checked' : ''}>
                                <span>${esc(t('Đặt làm template mặc định cho vai trò & loại tài liệu này', 'Set as default template for this persona & doc role'))}</span>
                            </label>

                            <div class="form-actions-end" style="gap:0.5rem;">
                                <button type="button" class="btn btn-secondary btn-sm" data-tph-action="close-modal" ${m.submitting ? 'disabled' : ''}>${esc(t('Hủy', 'Cancel'))}</button>
                                <button type="submit" class="btn btn-primary btn-sm" ${m.submitting ? 'disabled' : ''}>
                                    <i class="fa-solid ${m.submitting ? 'fa-spinner fa-spin' : 'fa-upload'}" aria-hidden="true"></i>
                                    ${esc(m.submitting ? t('Đang tải lên...', 'Uploading...') : t('Tải lên & Trích xuất Schema', 'Upload & Extract Schema'))}
                                </button>
                            </div>
                        </form>
                    `}
                </div>
            </div>
        `;
    }

    if (m.type === 'create' || m.type === 'edit') {
        const isEdit = m.type === 'edit';
        const f = m.form || {};
        const showMdEditor = !isEdit || ['markdown', 'md', 'txt'].includes(String(f.format_type || 'markdown').toLowerCase());
        return `
            <div class="tph-modal-backdrop" data-tph-modal-backdrop="true" role="dialog" aria-modal="true" aria-labelledby="tphMdModalTitle">
                <div class="card tph-modal">
                    <div class="tph-modal-head">
                        <h3 id="tphMdModalTitle">
                            <i class="fa-solid ${isEdit ? 'fa-pen-to-square' : 'fa-file-circle-plus'}" aria-hidden="true"></i>
                            ${esc(isEdit ? t('Chỉnh sửa Template', 'Edit Template') : t('Tạo Markdown Template mới', 'New Markdown Template'))}
                        </h3>
                        <button type="button" class="btn btn-secondary btn-sm" data-tph-action="close-modal" aria-label="Close">
                            <i class="fa-solid fa-xmark" aria-hidden="true"></i>
                        </button>
                    </div>

                    <form id="tphMdForm" class="stack-form">
                        ${m.error ? `
                            <div class="alert-banner alert-warning">
                                <div class="alert-banner-body">
                                    <i class="fa-solid fa-triangle-exclamation" aria-hidden="true"></i>
                                    <div>${esc(m.error)}</div>
                                </div>
                            </div>
                        ` : ''}

                        <div class="ai-settings-row">
                            <div class="form-group">
                                <label for="tphMdTitle">${esc(t('Tiêu đề Template', 'Template Title'))}</label>
                                <input type="text" id="tphMdTitle" value="${esc(f.title || '')}" required placeholder="e.g. Sprint Status Report">
                            </div>
                            <div class="form-group">
                                <label for="tphMdKey">${esc(t('Mã template_key', 'template_key'))}</label>
                                <input type="text" id="tphMdKey" class="code-font" value="${esc(f.template_key || '')}" ${isEdit ? 'readonly' : 'required'} placeholder="e.g. sprint_status_report">
                            </div>
                        </div>

                        <div class="ai-settings-row">
                            <div class="form-group">
                                <label for="tphMdCategory">${esc(t('Danh mục', 'Category'))}</label>
                                <select id="tphMdCategory">
                                    ${CATEGORY_OPTIONS.filter((c) => c.value !== 'all').map((c) => `
                                        <option value="${esc(c.value)}"${f.category === c.value ? ' selected' : ''}>${esc(t(c.vi, c.en))}</option>
                                    `).join('')}
                                </select>
                            </div>
                            <div class="form-group">
                                <label for="tphMdPersona">${esc(t('Vai trò đích', 'Target Persona'))}</label>
                                <select id="tphMdPersona">
                                    ${PERSONA_OPTIONS.map((p) => `
                                        <option value="${esc(p.value)}"${f.target_persona === p.value ? ' selected' : ''}>${esc(p.label)}</option>
                                    `).join('')}
                                </select>
                            </div>
                            <div class="form-group">
                                <label for="tphMdDocRole">${esc(t('Loại tài liệu (doc_role)', 'Doc Role'))}</label>
                                <input type="text" id="tphMdDocRole" list="tphDocRoleList" value="${esc(f.doc_role || 'spec')}" placeholder="spec">
                            </div>
                        </div>

                        <div class="form-group">
                            <label for="tphMdDesc">${esc(t('Mô tả', 'Description'))}</label>
                            <input type="text" id="tphMdDesc" value="${esc(f.description || '')}" placeholder="${esc(t('Mô tả ngắn...', 'Short description...'))}">
                        </div>

                        <div class="ai-settings-row">
                            <div class="form-group">
                                <label for="tphMdTags">${esc(t('Thẻ (phân tách dấu phẩy)', 'Tags (comma-separated)'))}</label>
                                <input type="text" id="tphMdTags" value="${esc(f.tags || '')}" placeholder="ba, srs, custom">
                            </div>
                            ${!isEdit && isAdminAccount() ? `
                                <div class="form-group">
                                    <label for="tphMdScope">${esc(t('Phạm vi', 'Scope'))}</label>
                                    <select id="tphMdScope">
                                        <option value="project"${f.scope !== '__global__' ? ' selected' : ''}>${esc(t('Dự án hiện tại', 'Current Project'))} (${esc(effectiveProjectId())})</option>
                                        <option value="__global__"${f.scope === '__global__' ? ' selected' : ''}>__global__ (Admin)</option>
                                    </select>
                                </div>
                            ` : ''}
                        </div>

                        ${showMdEditor ? `
                            <div class="form-group">
                                <label for="tphMdBody">${esc(t('Nội dung Markdown Template (hỗ trợ {{variables}})', 'Markdown Template Body (supports {{variables}})'))}</label>
                                <textarea id="tphMdBody" class="code-font" rows="9" required>${esc(f.markdown_template || '')}</textarea>
                            </div>
                        ` : `
                            <div class="field-hint">${esc(t('Đây là template nhị phân (.docx/.xlsx). Bạn đang sửa siêu dữ liệu; để thay nội dung tệp hãy dùng Upload với cùng template_key.', 'Binary template (.docx/.xlsx). Editing metadata only; re-upload with the same template_key to replace the file.'))}</div>
                        `}

                        <label class="checkbox-row" for="tphMdIsDefault">
                            <input type="checkbox" id="tphMdIsDefault" ${f.is_default ? 'checked' : ''}>
                            <span>${esc(t('Đặt làm mặc định cho vai trò & loại tài liệu này', 'Set as default for this persona & doc role'))}</span>
                        </label>

                        <div class="form-actions-end" style="gap:0.5rem;">
                            <button type="button" class="btn btn-secondary btn-sm" data-tph-action="close-modal" ${m.submitting ? 'disabled' : ''}>${esc(t('Hủy', 'Cancel'))}</button>
                            <button type="submit" class="btn btn-primary btn-sm" ${m.submitting ? 'disabled' : ''}>
                                <i class="fa-solid ${m.submitting ? 'fa-spinner fa-spin' : 'fa-floppy-disk'}" aria-hidden="true"></i>
                                ${esc(m.submitting ? t('Đang lưu...', 'Saving...') : (isEdit ? t('Lưu thay đổi', 'Save Changes') : t('Tạo Template', 'Create Template')))}
                            </button>
                        </div>
                    </form>
                </div>
            </div>
        `;
    }

    if (m.type === 'clone') {
        const f = m.form || {};
        return `
            <div class="tph-modal-backdrop" data-tph-modal-backdrop="true" role="dialog" aria-modal="true" aria-labelledby="tphCloneModalTitle">
                <div class="card tph-modal tph-modal-sm">
                    <div class="tph-modal-head">
                        <h3 id="tphCloneModalTitle"><i class="fa-regular fa-clone" aria-hidden="true"></i> ${esc(t('Nhân bản Template vào Dự án', 'Clone Template to Project'))}</h3>
                        <button type="button" class="btn btn-secondary btn-sm" data-tph-action="close-modal" aria-label="Close">
                            <i class="fa-solid fa-xmark" aria-hidden="true"></i>
                        </button>
                    </div>
                    <form id="tphCloneForm" class="stack-form">
                        ${m.error ? `
                            <div class="alert-banner alert-warning">
                                <div class="alert-banner-body">
                                    <i class="fa-solid fa-triangle-exclamation" aria-hidden="true"></i>
                                    <div>${esc(m.error)}</div>
                                </div>
                            </div>
                        ` : ''}
                        <p class="field-hint">
                            ${esc(t('Nguồn:', 'Source:'))} <strong>${esc(f.sourceTitle || '')}</strong>
                            (<span class="code-font">${esc(formatBadgeLabel(f.sourceFormat))}</span>)
                            → ${esc(t('Dự án', 'Project'))} <code class="code-font">${esc(effectiveProjectId())}</code>
                        </p>
                        <div class="form-group">
                            <label for="tphCloneKey">${esc(t('Mã template_key mới', 'New template_key'))}</label>
                            <input type="text" id="tphCloneKey" class="code-font" value="${esc(f.new_template_key || '')}" required>
                        </div>
                        <div class="form-group">
                            <label for="tphCloneTitle">${esc(t('Tiêu đề mới', 'New Title'))}</label>
                            <input type="text" id="tphCloneTitle" value="${esc(f.new_title || '')}" required>
                        </div>
                        <div class="form-actions-end" style="gap:0.5rem;">
                            <button type="button" class="btn btn-secondary btn-sm" data-tph-action="close-modal" ${m.submitting ? 'disabled' : ''}>${esc(t('Hủy', 'Cancel'))}</button>
                            <button type="submit" class="btn btn-primary btn-sm" ${m.submitting ? 'disabled' : ''}>
                                <i class="fa-solid ${m.submitting ? 'fa-spinner fa-spin' : 'fa-copy'}" aria-hidden="true"></i>
                                ${esc(m.submitting ? t('Đang nhân bản...', 'Cloning...') : t('Nhân bản', 'Clone Template'))}
                            </button>
                        </div>
                    </form>
                </div>
            </div>
        `;
    }

    return '';
}

function focusFirstModalElement(modalBackdrop) {
    if (!modalBackdrop) return;
    const target =
        modalBackdrop.querySelector(
            'input:not([type="hidden"]):not([type="file"]):not([disabled]), textarea:not([disabled]), select:not([disabled])'
        ) ||
        modalBackdrop.querySelector('button[data-tph-action="close-modal"]:not([disabled])') ||
        modalBackdrop.querySelector('button:not([disabled]), [tabindex]:not([tabindex="-1"])');
    if (target && typeof target.focus === 'function') {
        try {
            target.focus({ preventScroll: true });
        } catch (_) {
            target.focus();
        }
    }
}

function renderMainView() {
    if (!hostContainer) return;
    const prevActive = typeof document !== 'undefined' ? document.activeElement : null;
    const restoreSearchFocus = Boolean(prevActive && prevActive.id === 'tphFilterSearch');
    const prevModalFocusId = (
        prevActive &&
        prevActive.id &&
        typeof prevActive.closest === 'function' &&
        Boolean(prevActive.closest('.tph-modal-backdrop'))
    ) ? prevActive.id : '';
    const captureSel = restoreSearchFocus || Boolean(prevModalFocusId);
    const prevSelStart = captureSel && typeof prevActive.selectionStart === 'number' ? prevActive.selectionStart : null;
    const prevSelEnd = captureSel && typeof prevActive.selectionEnd === 'number' ? prevActive.selectionEnd : null;

    if (PBWorkbench.isPortalOnly()) {
        hostContainer.innerHTML = `
            <div class="card dh-empty-state">
                <div class="dh-empty-icon"><i class="fa-solid fa-lock" aria-hidden="true"></i></div>
                <h3>${esc(t('Khu vực hạn chế', 'Restricted Workspace'))}</h3>
                <p class="field-hint">${esc(t('Kho Template chỉ dành cho thành viên nội bộ dự án.', 'Template Hub is restricted to internal project collaborators.'))}</p>
            </div>
        `;
        return;
    }

    const totalCount = state.templates.length;
    const builtinCount = state.templates.filter((item) => item.is_builtin).length;
    const customCount = totalCount - builtinCount;
    const defaultCount = state.templates.filter((item) => item.is_default).length;
    const allowWrite = canWriteTemplates();

    hostContainer.innerHTML = `
        <datalist id="tphDocRoleList">
            ${DOC_ROLE_SUGGESTIONS.map((r) => `<option value="${esc(r)}"></option>`).join('')}
        </datalist>

        <div class="view-header dh-view-header tph-header">
            <div>
                <h2><i class="fa-solid fa-layer-group" aria-hidden="true"></i> ${esc(t('Kho Template (PM / BA / QC)', 'Template Hub (PM / BA / QC)'))}</h2>
                <p class="description-text">
                    ${esc(t('Quản lý template doanh nghiệp (.docx, .xlsx, .md, .csv, .txt), trích xuất schema tự động và xuất tệp đúng định dạng cho dự án', 'Manage corporate .docx, .xlsx, .md, .csv, and .txt templates with auto-extracted schemas & native-format export for'))}
                    <code class="code-font">${esc(effectiveProjectId())}</code>
                </p>
            </div>
            <div class="dh-header-actions">
                <button type="button" class="btn btn-secondary btn-sm" data-tph-action="refresh">
                    <i class="fa-solid fa-rotate" aria-hidden="true"></i> ${esc(t('Tải lại', 'Refresh'))}
                </button>
                ${allowWrite ? `
                    <button type="button" class="btn btn-secondary btn-sm" data-tph-action="open-create">
                        <i class="fa-solid fa-file-code" aria-hidden="true"></i> ${esc(t('Tạo Markdown Template', 'New Markdown Template'))}
                    </button>
                    <button type="button" class="btn btn-primary btn-sm" data-tph-action="open-upload">
                        <i class="fa-solid fa-cloud-arrow-up" aria-hidden="true"></i> ${esc(t('Tải lên Template', 'Upload Template'))}
                    </button>
                ` : ''}
            </div>
        </div>

        <div class="tph-kpi-strip">
            <div class="tph-kpi-pill"><span>${esc(t('Tổng số', 'Total'))}</span><strong>${esc(totalCount)}</strong></div>
            <div class="tph-kpi-pill"><span>${esc(t('Tùy chỉnh dự án', 'Project Custom'))}</span><strong>${esc(customCount)}</strong></div>
            <div class="tph-kpi-pill"><span>${esc(t('Hệ thống', 'Built-in'))}</span><strong>${esc(builtinCount)}</strong></div>
            <div class="tph-kpi-pill"><span>${esc(t('Mặc định', 'Defaults'))}</span><strong>${esc(defaultCount)}</strong></div>
        </div>

        ${renderMainStarterSamplesBarHtml()}

        <div class="card tph-filter-bar">
            <div class="tph-filter-group">
                <label class="tph-filter-label" for="tphFilterCategory">${esc(t('Vai trò', 'Category'))}</label>
                <select id="tphFilterCategory">
                    ${CATEGORY_OPTIONS.map((c) => `
                        <option value="${esc(c.value)}"${state.filters.category === c.value ? ' selected' : ''}>${esc(t(c.vi, c.en))}</option>
                    `).join('')}
                </select>
            </div>
            <div class="tph-filter-group">
                <label class="tph-filter-label" for="tphFilterFormat">${esc(t('Định dạng', 'Format'))}</label>
                <select id="tphFilterFormat">
                    ${FORMAT_OPTIONS.map((f) => `
                        <option value="${esc(f.value)}"${state.filters.format === f.value ? ' selected' : ''}>${esc(t(f.vi, f.en))}</option>
                    `).join('')}
                </select>
            </div>
            <div class="tph-filter-group tph-filter-search">
                <label class="tph-filter-label" for="tphFilterSearch">${esc(t('Tìm kiếm', 'Search'))}</label>
                <input type="search" id="tphFilterSearch" value="${esc(state.filters.q)}" placeholder="${esc(t('Tìm theo tiêu đề, key, thẻ, tên tệp...', 'Search title, template_key, tags, filename...'))}">
            </div>
            <div class="tph-filter-actions">
                <div class="dh-segmented" role="group" aria-label="View layout">
                    <button type="button" class="btn btn-sm ${state.filters.viewMode === 'cards' ? 'btn-primary' : 'btn-secondary'}" data-tph-action="view-mode" data-mode="cards" title="Cards">
                        <i class="fa-solid fa-grip" aria-hidden="true"></i>
                    </button>
                    <button type="button" class="btn btn-sm ${state.filters.viewMode === 'table' ? 'btn-primary' : 'btn-secondary'}" data-tph-action="view-mode" data-mode="table" title="Table">
                        <i class="fa-solid fa-list" aria-hidden="true"></i>
                    </button>
                </div>
            </div>
        </div>

        ${state.error ? `
            <div class="alert-banner alert-warning" style="margin-bottom:0.85rem;">
                <div class="alert-banner-body">
                    <i class="fa-solid fa-triangle-exclamation" aria-hidden="true"></i>
                    <div>${esc(state.error)}</div>
                </div>
            </div>
        ` : ''}

        <div class="tph-workspace-layout${state.inspector.open ? ' has-inspector' : ''}">
            <div class="tph-main-pane">
                ${state.loading ? `
                    <div class="card">
                        <div class="loader"><i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> ${esc(t('Đang tải danh sách template...', 'Loading templates...'))}</div>
                    </div>
                ` : state.templates.length === 0 ? `
                    <div class="card dh-empty-state">
                        <div class="dh-empty-icon"><i class="fa-solid fa-folder-open" aria-hidden="true"></i></div>
                        <h4>${esc(t('Không có template nào khớp bộ lọc', 'No templates match your filter'))}</h4>
                        <p class="field-hint">${esc(t('Thử đổi bộ lọc hoặc tải lên template .docx / .xlsx mới cho dự án.', 'Try adjusting filters or upload a corporate .docx / .xlsx template.'))}</p>
                    </div>
                ` : (state.filters.viewMode === 'table' ? renderTableViewHtml() : renderCardsViewHtml())}
            </div>

            ${renderInspectorDrawerHtml()}
        </div>

        ${renderModalHtml()}
    `;

    if (state.modal.type) {
        const modalBackdrop = hostContainer.querySelector('.tph-modal-backdrop');
        if (modalBackdrop) {
            const restoredEl = prevModalFocusId && typeof document !== 'undefined'
                ? document.getElementById(prevModalFocusId)
                : null;
            if (restoredEl && modalBackdrop.contains(restoredEl) && !restoredEl.disabled && typeof restoredEl.focus === 'function') {
                try {
                    restoredEl.focus({ preventScroll: true });
                } catch (_) {
                    restoredEl.focus();
                }
                if (prevSelStart !== null && prevSelEnd !== null && typeof restoredEl.setSelectionRange === 'function') {
                    try { restoredEl.setSelectionRange(prevSelStart, prevSelEnd); } catch (_) {}
                }
            } else {
                focusFirstModalElement(modalBackdrop);
            }
        }
    } else if (restoreSearchFocus) {
        const searchEl = hostContainer.querySelector('#tphFilterSearch');
        if (searchEl && typeof searchEl.focus === 'function') {
            searchEl.focus({ preventScroll: true });
            if (prevSelStart !== null && prevSelEnd !== null && typeof searchEl.setSelectionRange === 'function') {
                try { searchEl.setSelectionRange(prevSelStart, prevSelEnd); } catch (_) {}
            }
        }
    }
}

// =========================================================================
// Event Delegation (Zero inline on*= handlers)
// =========================================================================

function findTemplateById(id) {
    return state.templates.find((item) => item.id === id) || (state.inspector.template?.id === id ? state.inspector.template : null);
}

function syncUploadFormFromDom() {
    const formEl = hostContainer?.querySelector('#tphUploadForm');
    if (!formEl) return;
    const f = state.modal.form || {};
    f.title = formEl.querySelector('#tphUploadTitle')?.value ?? f.title ?? '';
    f.template_key = formEl.querySelector('#tphUploadKey')?.value ?? f.template_key ?? '';
    f.category = formEl.querySelector('#tphUploadCategory')?.value ?? f.category ?? 'ba';
    f.target_persona = formEl.querySelector('#tphUploadPersona')?.value ?? f.target_persona ?? 'ba';
    f.doc_role = formEl.querySelector('#tphUploadDocRole')?.value ?? f.doc_role ?? 'spec';
    f.description = formEl.querySelector('#tphUploadDesc')?.value ?? f.description ?? '';
    f.tags = formEl.querySelector('#tphUploadTags')?.value ?? f.tags ?? '';
    f.is_default = Boolean(formEl.querySelector('#tphUploadIsDefault')?.checked);
    f.sheet_name = formEl.querySelector('#tphUploadSheetName')?.value ?? f.sheet_name ?? '';
    f.header_row = formEl.querySelector('#tphUploadHeaderRow')?.value ?? f.header_row ?? '';
    const scopeEl = formEl.querySelector('#tphUploadScope');
    if (scopeEl) f.scope = scopeEl.value;
    state.modal.form = f;
}

function handleSelectedUploadFile(file) {
    if (!file) return;
    syncUploadFormFromDom();
    pendingUploadFile = file;
    const f = state.modal.form || {};
    f.fileName = file.name;
    if (!String(f.title || '').trim()) {
        f.title = file.name.replace(/\.[^.]+$/, '').replace(/[_-]+/g, ' ').trim();
    }
    if (!String(f.template_key || '').trim()) {
        f.template_key = slugifyTemplateKey(file.name);
    }
    state.modal.form = f;
    state.modal.error = '';
    renderMainView();
}

function handleDocumentKeydown(e) {
    if (e.key !== 'Escape' || !state.modal.type || state.modal.submitting) return;
    if (!hostContainer || !hostContainer.querySelector('.tph-modal-backdrop')) return;
    const isHiddenTab = hostContainer.classList?.contains('tab-content') && !hostContainer.classList.contains('active');
    if (isHiddenTab) return;
    e.preventDefault();
    closeModal();
}

function bindDocumentKeydownOnce() {
    if (documentKeydownBound || typeof document === 'undefined') return;
    document.addEventListener('keydown', handleDocumentKeydown);
    documentKeydownBound = true;
}

function bindContainerEvents(container) {
    if (!container) return;
    bindDocumentKeydownOnce();
    if (boundContainer === container) return;
    boundContainer = container;

    container.addEventListener('click', async (e) => {
        if (e.target.getAttribute && e.target.getAttribute('data-tph-modal-backdrop') === 'true') {
            if (!state.modal.submitting) closeModal();
            return;
        }

        const actionEl = e.target.closest('[data-tph-action]');
        if (!actionEl) return;
        const action = actionEl.getAttribute('data-tph-action');
        const templateId = actionEl.getAttribute('data-template-id') || '';

        if (action === 'refresh') {
            await loadTemplates();
        } else if (action === 'open-upload') {
            openUploadModal();
        } else if (action === 'open-create') {
            openCreateMarkdownModal();
        } else if (action === 'close-modal') {
            if (!state.modal.submitting) closeModal();
        } else if (action === 'close-inspector') {
            state.inspector.open = false;
            renderMainView();
        } else if (action === 'view-mode') {
            const mode = actionEl.getAttribute('data-mode');
            if (mode === 'cards' || mode === 'table') {
                state.filters.viewMode = mode;
                renderMainView();
            }
        } else if (action === 'inspector-tab') {
            const tab = actionEl.getAttribute('data-tab');
            if (tab === 'schema' || tab === 'preview' || tab === 'export') {
                state.inspector.activeTab = tab;
                renderMainView();
            }
        } else if (action === 'toggle-preview-raw') {
            state.inspector.previewRaw = !state.inspector.previewRaw;
            renderMainView();
        } else if (action === 'preview') {
            await previewTemplate(templateId, { activeTab: 'schema' });
        } else if (action === 'test-export') {
            await previewTemplate(templateId, { activeTab: 'export' });
        } else if (action === 'inspect-uploaded') {
            const uploadedWarnings = Array.isArray(state.modal.uploadResult?.warnings) ? state.modal.uploadResult.warnings : [];
            closeModal();
            await previewTemplate(templateId, { activeTab: 'schema', warnings: uploadedWarnings });
        } else if (action === 'download') {
            const tpl = findTemplateById(templateId);
            await handleDownloadTemplate(tpl);
        } else if (action === 'download-sample') {
            const kind = actionEl.getAttribute('data-sample-kind') || '';
            await downloadStarterSample(kind);
        } else if (action === 'toggle-starter-bar') {
            state.starterBarOpen = !state.starterBarOpen;
            renderMainView();
        } else if (action === 'set-default') {
            const tpl = findTemplateById(templateId);
            await handleSetDefault(tpl);
        } else if (action === 'open-clone') {
            const tpl = findTemplateById(templateId);
            openCloneModal(tpl);
        } else if (action === 'open-edit') {
            await openEditModal(templateId);
        } else if (action === 'delete') {
            const tpl = findTemplateById(templateId);
            await handleDeleteTemplate(tpl);
        }
    });

    container.addEventListener('change', async (e) => {
        const target = e.target;
        if (!target) return;

        if (target.id === 'tphFilterCategory') {
            state.filters.category = target.value || 'all';
            await loadTemplates();
        } else if (target.id === 'tphFilterFormat') {
            state.filters.format = target.value || 'all';
            await loadTemplates();
        } else if (target.id === 'tphUploadFileInput') {
            const file = target.files?.[0];
            if (file) handleSelectedUploadFile(file);
        }
    });

    container.addEventListener('input', (e) => {
        const target = e.target;
        if (!target) return;
        if (target.id === 'tphFilterSearch') {
            state.filters.q = target.value;
            if (searchDebounceTimer) clearTimeout(searchDebounceTimer);
            searchDebounceTimer = setTimeout(() => {
                loadTemplates();
            }, 260);
        }
    });

    container.addEventListener('submit', async (e) => {
        const form = e.target;
        if (!form || !form.id) return;
        if (form.id === 'tphUploadForm') {
            e.preventDefault();
            await submitUploadModal(form);
        } else if (form.id === 'tphMdForm') {
            e.preventDefault();
            await submitCreateOrEditMarkdownModal(form);
        } else if (form.id === 'tphCloneForm') {
            e.preventDefault();
            await submitCloneModal(form);
        } else if (form.id === 'tphTestExportForm') {
            e.preventDefault();
            await submitTestRenderExport(form);
        }
    });

    container.addEventListener('dragover', (e) => {
        const dz = e.target.closest('#tphDropzone');
        if (!dz) return;
        e.preventDefault();
        dz.classList.add('is-dragover');
    });

    container.addEventListener('dragleave', (e) => {
        const dz = e.target.closest('#tphDropzone');
        if (!dz) return;
        dz.classList.remove('is-dragover');
    });

    container.addEventListener('drop', (e) => {
        const dz = e.target.closest('#tphDropzone');
        if (!dz) return;
        e.preventDefault();
        dz.classList.remove('is-dragover');
        const file = e.dataTransfer?.files?.[0];
        if (file) handleSelectedUploadFile(file);
    });
}

// =========================================================================
// Lifecycle Hooks & Global Export
// =========================================================================

export async function onActivate(payload = {}) {
    if (payload.container && !hostContainer) {
        hostContainer = payload.container;
        bindContainerEvents(hostContainer);
    } else if (!hostContainer) {
        hostContainer = document.getElementById('templateHubTab');
        if (hostContainer) bindContainerEvents(hostContainer);
    }

    const ctx = payload.context || PBWorkbench.getContext();
    const nextProj = ctx.projectId || 'default';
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

    if (ctxChanged) {
        state.inspector.open = false;
        state.inspector.template = null;
    }

    if (ctxChanged || contextDirty || state.templates.length === 0) {
        contextDirty = false;
        void loadStarterSamples();
        await loadTemplates();
    } else {
        void loadStarterSamples();
        renderMainView();
    }
}

export async function init({ container } = {}) {
    if (!initialized) {
        initialized = true;
        hostContainer = container || document.getElementById('templateHubTab');
        if (hostContainer) {
            bindContainerEvents(hostContainer);
        }
    }
}

PBWorkbench.registerTabHooks('templateHubTab', onActivate);

PBWorkbench.subscribeContext((nextCtx) => {
    const tabEl = hostContainer || document.getElementById('templateHubTab');
    const nextProj = nextCtx?.projectId || 'default';
    const nextSrc = nextCtx?.sourceId || '';
    const nextBr = nextCtx?.branch || 'main';

    if (nextProj === state.projectId && nextSrc === state.sourceId && nextBr === state.branch) {
        return;
    }

    state.projectId = nextProj;
    state.sourceId = nextSrc;
    state.branch = nextBr;
    state.inspector.open = false;
    state.inspector.template = null;

    if (tabEl && tabEl.classList.contains('active')) {
        loadTemplates();
    } else {
        contextDirty = true;
    }
});

PBWorkbench.subscribeAccount(() => {
    const tabEl = hostContainer || document.getElementById('templateHubTab');
    if (tabEl && tabEl.classList.contains('active')) {
        renderMainView();
    }
});

const PBTemplateHubApi = {
    init,
    onActivate,
    loadTemplates,
    loadStarterSamples,
    downloadStarterSample,
    openUploadModal,
    previewTemplate
};

if (typeof window !== 'undefined') {
    window.PBTemplateHub = PBTemplateHubApi;
}

export default PBTemplateHubApi;
