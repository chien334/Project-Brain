/**
 * ProjectBrain M9 — Document Discovery & Working Set Focus Picker (`doc_scope_picker.js`)
 *
 * Responsibilities:
 * - Renders Focus Scope Pill inside `#docScopePickerSlot` for both internal users and `client` portal users.
 * - Auto-hydrates active working set & accessible doc counts when project context or account changes.
 * - Provides 3-tab `<dialog>` modal:
 *   1. Tìm & Chọn nhanh (Discovery Triage via `POST /dms/discover`)
 *   2. Bộ tài liệu của tôi (Saved Working Sets CRUD + Activate/Deactivate)
 *   3. Phân quyền Tài liệu (ACL Manager — visible ONLY to `admin` / `pm`)
 */

import { PBWorkbench } from './workbench_bridge.js';
import {
    DEFAULT_TAXONOMY,
    buildRoleSelectOptionsHtml,
    resolveDocGroupFromTaxonomy
} from './doc_server_picker.js';

const STYLE_ID = 'docScopePickerStyles';
const DIALOG_ID = 'docScopePickerDialog';
const SLOT_ID = 'docScopePickerSlot';

const esc = (val) => PBWorkbench.escapeHTML(val);

function getPickerLocale() {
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
    return String(raw || 'vi').toLowerCase().startsWith('en') ? 'en' : 'vi';
}

function getTaxonomyGroups(tax = null) {
    const src = (tax && Array.isArray(tax.groups) && tax.groups.length > 0) ? tax : DEFAULT_TAXONOMY;
    return [...src.groups].sort((a, b) => Number(a.sort_order ?? 99) - Number(b.sort_order ?? 99));
}

function getTaxonomyTypes(tax = null) {
    const src = (tax && Array.isArray(tax.types) && tax.types.length > 0) ? tax : DEFAULT_TAXONOMY;
    return src.types;
}

function getGroupMeta(groupId, tax = null) {
    const id = String(groupId || '').trim();
    return getTaxonomyGroups(tax).find(g => g.id === id) || null;
}

function formatGroupChipLabel(group) {
    const isEn = getPickerLocale() === 'en';
    const num = String(group.id || '').match(/^(\d{2})-/)?.[1] || '';
    const label = isEn ? (group.label_en || group.id) : (group.label_vi || group.label_en || group.id);
    return num ? `${num}. ${label}` : label;
}

function formatGroupShortBadge(groupId, tax = null) {
    const meta = getGroupMeta(groupId, tax);
    if (!meta) return groupId || '11-general';
    const isEn = getPickerLocale() === 'en';
    return isEn ? (meta.label_en || meta.id) : (meta.label_vi || meta.label_en || meta.id);
}

function buildFilteredRoleOptionsHtml(selectedRole, tax, selectedGroups) {
    const groups = getTaxonomyGroups(tax);
    const types = getTaxonomyTypes(tax);
    const aliases = (tax && tax.aliases && typeof tax.aliases === 'object') ? tax.aliases : DEFAULT_TAXONOMY.aliases;
    const isEn = getPickerLocale() === 'en';
    const activeGroupSet = selectedGroups instanceof Set ? selectedGroups : new Set();
    const scopedTax = activeGroupSet.size > 0
        ? {
            groups: groups.filter(g => activeGroupSet.has(g.id)),
            types: types.filter(t => activeGroupSet.has(t.group_id)),
            aliases
        }
        : { groups, types, aliases };
    return buildRoleSelectOptionsHtml(selectedRole, scopedTax, {
        includeBlank: true,
        blankLabel: isEn
            ? (activeGroupSet.size > 0 ? 'All roles in selected groups' : 'All roles')
            : (activeGroupSet.size > 0 ? 'Tất cả loại trong nhóm đã chọn' : 'Tất cả loại tài liệu')
    });
}

function formatVersionTag(v) {
    const raw = String(v ?? '').trim();
    if (!raw) return '';
    const cleaned = raw.replace(/^v+/i, '');
    return cleaned ? `v${cleaned}` : raw;
}

let initialized = false;
let hydrateSeq = 0;
let lastHydratedKey = '';
let activeTab = 'discover'; // 'discover' | 'sets' | 'acl'

const state = {
    taxonomy: DEFAULT_TAXONOMY,
    taxonomyLoaded: false,
    knownFolders: [],
    query: '',
    docGroups: new Set(),
    docRole: '',
    folderPrefix: '',
    discoverLoading: false,
    discoverError: '',
    discoverSearchedCount: null,
    discoverTotalCount: null,
    filteredAccessibleCount: null,
    discoverMatches: [],
    draftSelectedKeys: new Set(),
    workingSets: [],
    setsLoading: false,
    setsError: '',
    aclLoading: false,
    aclError: '',
    aclRules: [],
    enforceDocAcl: false,
    policySaving: false
};

async function ensureTaxonomyLoaded() {
    if (state.taxonomyLoaded) return state.taxonomy;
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

async function loadKnownFolders() {
    try {
        const ctx = PBWorkbench.getContext();
        const params = new URLSearchParams({
            project_id: ctx.projectId || 'default',
            branch: ctx.branch && ctx.branch !== '%' ? ctx.branch : 'main',
            include_shared: 'true'
        });
        const data = await PBWorkbench.apiJson(`/sources/folders?${params.toString()}`);
        state.knownFolders = Array.isArray(data?.folders) ? data.folders : [];
    } catch (_) {
        state.knownFolders = [];
    }
}

function getScopedFilterSummary() {
    const parts = [];
    const groupsArr = Array.from(state.docGroups);
    if (groupsArr.length > 0) {
        parts.push(groupsArr.join(' + '));
    }
    if (state.docRole) parts.push(`role:${state.docRole}`);
    if (state.folderPrefix.trim()) parts.push(`folder:${state.folderPrefix.trim()}`);
    return parts.join(' · ');
}

function isAclManager(accountInput = null) {
    const account = accountInput ?? PBWorkbench.getAccount();
    if (!account || PBWorkbench.isPortalOnly()) return false;
    const role = String(account.role || '').trim().toLowerCase();
    const activePersona = String(account.active_persona || '').trim().toLowerCase();
    const primaryPersona = String(account.primary_persona || '').trim().toLowerCase();
    return role === 'admin' || activePersona === 'pm' || primaryPersona === 'pm';
}

function parseDocKeys(raw) {
    if (Array.isArray(raw)) {
        return raw.map(v => String(v || '').trim()).filter(Boolean);
    }
    if (typeof raw === 'string' && raw.trim()) {
        try {
            const parsed = JSON.parse(raw);
            if (Array.isArray(parsed)) {
                return parsed.map(v => String(v || '').trim()).filter(Boolean);
            }
        } catch (_) {
            return raw.split(',').map(v => v.trim()).filter(Boolean);
        }
    }
    return [];
}

function normalizeWorkingSet(ws) {
    if (!ws || typeof ws !== 'object') return null;
    const id = ws.id ?? ws.working_set_id;
    const docKeys = parseDocKeys(ws.effective_doc_keys ?? ws.selected_doc_keys ?? ws.doc_keys);
    const effectiveCountRaw = ws.effective_docs_count ?? ws.effective_count ?? docKeys.length;
    const revokedCountRaw = ws.revoked_count ?? ws.revoked_docs_count ?? (Array.isArray(ws.revoked_doc_keys) ? ws.revoked_doc_keys.length : 0);
    return {
        id: id !== undefined && id !== null ? String(id) : '',
        name: String(ws.name || 'Unnamed Working Set'),
        description: String(ws.description || ''),
        isActive: Boolean(ws.is_active || ws.active),
        docKeys,
        effectiveDocsCount: Number.isFinite(Number(effectiveCountRaw)) ? Number(effectiveCountRaw) : docKeys.length,
        revokedCount: Number.isFinite(Number(revokedCountRaw)) ? Number(revokedCountRaw) : 0,
        updatedAt: ws.updated_at || ws.created_at || ''
    };
}

function injectStyles() {
    if (typeof document === 'undefined' || document.getElementById(STYLE_ID)) return;
    const style = document.createElement('style');
    style.id = STYLE_ID;
    style.textContent = `
        .doc-scope-slot { display: inline-flex; align-items: center; flex-shrink: 0; }
        .doc-scope-pill-group {
            display: inline-flex; align-items: center; gap: 0.25rem;
            border-radius: 999px; border: 1px solid var(--border-subtle);
            background: var(--bg-elevated); padding: 0.18rem 0.4rem;
            max-width: 310px; font-size: 0.78rem;
            transition: border-color var(--transition), background var(--transition);
        }
        .doc-scope-pill-group.is-scoped {
            border-color: var(--brand);
            background: var(--brand-tint);
            color: var(--brand);
        }
        .doc-scope-pill-btn {
            display: inline-flex; align-items: center; gap: 0.35rem;
            background: transparent; border: none; color: inherit;
            font: inherit; font-weight: 600; cursor: pointer;
            padding: 0.1rem 0.25rem; min-width: 0; white-space: nowrap;
            overflow: hidden; text-overflow: ellipsis;
        }
        .doc-scope-pill-btn:hover { opacity: 0.85; }
        .doc-scope-pill-label { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; max-width: 225px; }
        .doc-scope-clear-btn {
            display: inline-flex; align-items: center; gap: 0.2rem;
            border: 1px solid var(--border-strong); background: var(--bg-surface);
            color: var(--text-primary); border-radius: 999px; cursor: pointer;
            font-size: 0.7rem; font-weight: 600; padding: 0.08rem 0.42rem; flex-shrink: 0;
        }
        .doc-scope-clear-btn:hover { border-color: var(--danger); color: var(--danger); }
        .doc-scope-dialog { width: min(95vw, 880px); max-height: min(88vh, 740px); padding: 1.25rem; overflow: hidden; }
        .doc-scope-dialog[open] { display: flex; flex-direction: column; gap: 0.75rem; }
        .doc-scope-tabs {
            display: flex; align-items: center; gap: 0.4rem;
            border-bottom: 1px solid var(--border-subtle); padding-bottom: 0.5rem; flex-wrap: wrap;
            flex-shrink: 0;
        }
        .doc-scope-tab-btn {
            background: transparent; border: 1px solid transparent; color: var(--text-muted);
            padding: 0.4rem 0.75rem; border-radius: var(--radius-sm); cursor: pointer;
            font-size: 0.83rem; font-weight: 600; transition: all var(--transition);
        }
        .doc-scope-tab-btn:hover { color: var(--text-primary); background: var(--bg-elevated); }
        .doc-scope-tab-btn.active {
            color: var(--brand); background: var(--brand-tint); border-color: var(--brand);
        }
        .doc-scope-body {
            overflow: hidden; flex: 1 1 auto; min-height: 0;
            display: flex; flex-direction: column; gap: 0.75rem;
        }
        .doc-scope-filter-grid {
            display: grid; grid-template-columns: minmax(180px, 2fr) minmax(130px, 1fr) minmax(130px, 1fr) auto;
            gap: 0.55rem; align-items: end; flex-shrink: 0;
        }
        @media (max-width: 720px) {
            .doc-scope-filter-grid { grid-template-columns: 1fr; }
        }
        .doc-scope-filter-grid label { display: block; font-size: 0.74rem; font-weight: 600; color: var(--text-muted); margin-bottom: 0.2rem; }
        .doc-scope-group-chips-row {
            display: flex; align-items: center; gap: 0.32rem; flex-wrap: wrap;
            flex-shrink: 0;
        }
        .doc-scope-group-chips-label {
            font-size: 0.72rem; font-weight: 600; color: var(--text-muted);
            margin-right: 0.15rem; white-space: nowrap;
        }
        .doc-scope-group-chip {
            display: inline-flex; align-items: center; gap: 0.25rem;
            padding: 0.18rem 0.52rem; border-radius: 999px;
            border: 1px solid var(--border-subtle); background: var(--bg-elevated);
            color: var(--text-muted); font: inherit; font-size: 0.72rem; font-weight: 600;
            cursor: pointer; transition: border-color var(--transition), background var(--transition), color var(--transition);
        }
        .doc-scope-group-chip:hover { border-color: var(--brand); color: var(--text-primary); }
        .doc-scope-group-chip.is-active {
            border-color: var(--brand); background: var(--brand-tint); color: var(--brand);
        }
        .doc-scope-group-chip.is-clear {
            border-style: dashed; color: var(--danger);
        }
        .doc-scope-group-badge {
            display: inline-flex; align-items: center; gap: 0.22rem;
            padding: 0.08rem 0.42rem; border-radius: 999px; font-size: 0.69rem; font-weight: 600;
            background: var(--brand-tint); color: var(--brand); border: 1px solid var(--border-subtle);
        }
        .doc-scope-group-badge[data-doc-group="10-client-qa"] {
            background: rgba(245, 158, 11, 0.14); color: #b45309; border-color: rgba(245, 158, 11, 0.35);
        }
        .doc-scope-group-badge[data-doc-group="05-testing-qa"] {
            background: rgba(16, 185, 129, 0.14); color: #047857; border-color: rgba(16, 185, 129, 0.35);
        }
        .doc-scope-group-badge[data-doc-group="08-security-compliance"] {
            background: rgba(239, 68, 68, 0.12); color: #b91c1c; border-color: rgba(239, 68, 68, 0.32);
        }
        @media (prefers-color-scheme: dark) {
            .doc-scope-group-badge[data-doc-group="10-client-qa"] { color: #fbbf24; }
            .doc-scope-group-badge[data-doc-group="05-testing-qa"] { color: #6ee7b7; }
            .doc-scope-group-badge[data-doc-group="08-security-compliance"] { color: #fca5a5; }
        }
        .doc-scope-filter-grid input, .doc-scope-filter-grid select,
        .doc-scope-acl-form input, .doc-scope-acl-form select,
        .doc-scope-save-row input {
            width: 100%; padding: 0.42rem 0.6rem; border-radius: var(--radius-sm);
            border: 1px solid var(--border-subtle); background: var(--bg-elevated);
            color: var(--text-primary); font-size: 0.85rem;
        }
        .doc-scope-toolbar {
            display: flex; align-items: center; justify-content: space-between;
            gap: 0.6rem; flex-wrap: wrap; padding: 0.45rem 0.65rem;
            border-radius: var(--radius-sm); background: var(--bg-elevated);
            border: 1px solid var(--border-subtle); font-size: 0.8rem; flex-shrink: 0;
        }
        .doc-scope-toolbar-actions { display: flex; align-items: center; gap: 0.4rem; flex-wrap: wrap; }
        .doc-scope-match-list, .doc-scope-sets-list, .doc-scope-acl-list {
            display: flex; flex-direction: column; gap: 0.6rem;
            max-height: 44vh; overflow-y: auto; flex: 1 1 auto; min-height: 120px; padding-right: 0.25rem;
        }
        .doc-scope-match-card {
            display: flex; gap: 0.75rem; align-items: flex-start;
            padding: 0.75rem 0.85rem; border-radius: var(--radius-md);
            border: 1px solid var(--border-subtle); background: var(--bg-surface);
            transition: border-color var(--transition);
        }
        .doc-scope-match-card.is-selected { border-color: var(--brand); background: var(--brand-tint); }
        .doc-scope-match-main { flex: 1 1 auto; min-width: 0; display: flex; flex-direction: column; gap: 0.35rem; }
        .doc-scope-match-top { display: flex; align-items: center; justify-content: space-between; gap: 0.5rem; flex-wrap: wrap; }
        .doc-scope-match-title { font-weight: 600; font-size: 0.9rem; color: var(--text-primary); }
        .doc-scope-match-meta { display: flex; align-items: center; gap: 0.4rem; flex-wrap: wrap; font-size: 0.74rem; color: var(--text-muted); }
        .doc-scope-rel-wrap { display: inline-flex; align-items: center; gap: 0.4rem; min-width: 110px; }
        .doc-scope-rel-bar { width: 64px; height: 6px; border-radius: 999px; background: var(--border-subtle); overflow: hidden; }
        .doc-scope-rel-fill { height: 100%; background: var(--brand); border-radius: 999px; }
        .doc-scope-unit-chips { display: flex; align-items: center; gap: 0.3rem; flex-wrap: wrap; }
        .doc-scope-chip {
            font-size: 0.71rem; padding: 0.12rem 0.45rem; border-radius: 999px;
            background: var(--bg-elevated); border: 1px solid var(--border-subtle); color: var(--text-primary);
        }
        .doc-scope-snippet {
            font-size: 0.78rem; color: var(--text-muted); line-height: 1.45;
            background: var(--bg-elevated); padding: 0.4rem 0.55rem; border-radius: var(--radius-sm);
            border-left: 2px solid var(--border-strong); word-break: break-word;
        }
        .doc-scope-footer-actions {
            display: flex; align-items: center; justify-content: space-between; gap: 0.75rem;
            flex-wrap: wrap; padding-top: 0.65rem; border-top: 1px solid var(--border-subtle);
            flex-shrink: 0; position: sticky; bottom: 0; background: var(--bg-surface); z-index: 2;
        }
        .doc-scope-save-row { display: flex; align-items: center; gap: 0.45rem; flex: 1 1 320px; min-width: 0; }
        .doc-scope-set-card, .doc-scope-acl-row {
            display: flex; align-items: center; justify-content: space-between; gap: 0.75rem; flex-wrap: wrap;
            padding: 0.75rem 0.85rem; border-radius: var(--radius-md);
            border: 1px solid var(--border-subtle); background: var(--bg-surface);
        }
        .doc-scope-set-card.is-active { border-color: var(--brand); background: var(--brand-tint); }
        .doc-scope-amber-warn {
            display: inline-flex; align-items: center; gap: 0.3rem;
            font-size: 0.74rem; font-weight: 600; padding: 0.15rem 0.5rem;
            border-radius: 999px; background: var(--amber-tint); color: var(--amber);
        }
        .doc-scope-acl-form {
            display: grid; grid-template-columns: repeat(auto-fit, minmax(130px, 1fr));
            gap: 0.5rem; padding: 0.75rem; border-radius: var(--radius-md);
            border: 1px solid var(--border-subtle); background: var(--bg-elevated);
            align-items: end;
        }
        .doc-scope-acl-form label { display: block; font-size: 0.72rem; font-weight: 600; color: var(--text-muted); margin-bottom: 0.2rem; }
        .doc-scope-policy-banner {
            display: flex; align-items: center; justify-content: space-between; gap: 0.75rem; flex-wrap: wrap;
            padding: 0.7rem 0.85rem; border-radius: var(--radius-md);
            border: 1px solid var(--border-subtle); background: var(--bg-elevated);
        }
    `;
    document.head.appendChild(style);
}

function renderPill() {
    const slot = document.getElementById(SLOT_ID);
    if (!slot) return;

    const account = PBWorkbench.getAccount();
    if (!account) {
        slot.hidden = true;
        slot.innerHTML = '';
        return;
    }

    slot.hidden = false;
    const ctx = PBWorkbench.getContext();
    const authCount = Number(ctx.authorizedDocsCount || 0);
    const selectedCount = Array.isArray(ctx.selectedDocKeys) ? ctx.selectedDocKeys.length : 0;
    const isScoped = Boolean(ctx.workingSetId) || selectedCount > 0;

    if (isScoped) {
        const name = ctx.workingSetName || 'Ad-hoc Focus';
        const label = `🎯 Focus: ${selectedCount} / ${authCount} docs (${name})`;
        slot.innerHTML = `
            <div class="doc-scope-pill-group is-scoped" title="${esc(label)}">
                <button type="button" id="btnOpenDocScopePicker" class="doc-scope-pill-btn" aria-haspopup="dialog">
                    <span class="doc-scope-pill-label">${esc(label)}</span>
                </button>
                <button type="button" id="btnClearDocScopePill" class="doc-scope-clear-btn" aria-label="Clear document focus scope" title="Clear focus scope">
                    × Clear
                </button>
            </div>
        `;
    } else {
        const label = `📚 Scope: All ${authCount} docs`;
        slot.innerHTML = `
            <div class="doc-scope-pill-group" title="${esc(label)} — Click to focus or manage working sets">
                <button type="button" id="btnOpenDocScopePicker" class="doc-scope-pill-btn" aria-haspopup="dialog">
                    <span class="doc-scope-pill-label">${esc(label)}</span>
                </button>
            </div>
        `;
    }

    const btnOpen = slot.querySelector('#btnOpenDocScopePicker');
    if (btnOpen) {
        btnOpen.addEventListener('click', () => openModal());
    }
    const btnClear = slot.querySelector('#btnClearDocScopePill');
    if (btnClear) {
        btnClear.addEventListener('click', async (e) => {
            e.stopPropagation();
            await clearScope();
        });
    }
}

async function clearScope() {
    const ctx = PBWorkbench.getContext();
    const prevSetId = ctx.workingSetId;
    PBWorkbench.clearDocScope();
    state.draftSelectedKeys.clear();
    if (prevSetId) {
        try {
            await PBWorkbench.apiFetch(`/dms/working-sets/${encodeURIComponent(prevSetId)}/deactivate`, {
                method: 'POST',
                silentAuth: true
            });
        } catch (_) {
            // Ignore if deactivate endpoint unavailable
        }
    }
    if (isDialogOpen()) {
        renderModalBody();
    }
}

function isDialogOpen() {
    const dlg = document.getElementById(DIALOG_ID);
    return Boolean(dlg && dlg.open);
}

function getOrCreateDialog() {
    let dlg = document.getElementById(DIALOG_ID);
    if (dlg) return dlg;
    dlg = document.createElement('dialog');
    dlg.id = DIALOG_ID;
    dlg.className = 'wb-dialog doc-scope-dialog';
    dlg.setAttribute('aria-labelledby', 'docScopeDialogTitle');
    document.body.appendChild(dlg);
    return dlg;
}

async function hydrateScopeForContext({ force = false } = {}) {
    const account = PBWorkbench.getAccount();
    if (!account) {
        hydrateSeq += 1;
        lastHydratedKey = '';
        PBWorkbench.clearDocScope({ keepCounts: false, silent: true });
        renderPill();
        return;
    }

    const ctx = PBWorkbench.getContext();
    const projectId = ctx.projectId || 'default';
    const branch = ctx.branch && ctx.branch !== '%' ? ctx.branch : 'main';
    const userKey = account.username || ctx.userId || 'default';
    const nextKey = `${projectId}::${branch}::${userKey}`;

    if (!force && nextKey === lastHydratedKey) {
        return;
    }

    const prevProj = lastHydratedKey ? lastHydratedKey.split('::')[0] : '';
    const projectChanged = Boolean(prevProj && prevProj !== projectId);
    const seq = ++hydrateSeq;
    lastHydratedKey = nextKey;

    if (projectChanged) {
        state.discoverMatches = [];
        state.discoverSearchedCount = null;
        state.discoverTotalCount = null;
        state.filteredAccessibleCount = null;
        state.knownFolders = [];
        state.workingSets = [];
        state.draftSelectedKeys.clear();
        PBWorkbench.setDocScope({
            workingSetId: null,
            workingSetName: '',
            selectedDocKeys: [],
            authorizedDocsCount: 0,
            totalProjectDocs: 0,
            revokedCount: 0
        }, { silent: true });
        renderPill();
    }

    try {
        const params = new URLSearchParams({ project_id: projectId });
        if (branch) params.set('branch', branch);
        const [setsRes, accessRes] = await Promise.allSettled([
            PBWorkbench.apiFetch(`/dms/working-sets?${params.toString()}`, { silentAuth: true }),
            PBWorkbench.apiFetch(`/dms/my-accessible-docs?${params.toString()}`, { silentAuth: true })
        ]);

        if (seq !== hydrateSeq) return;

        let authCount = projectChanged ? 0 : ctx.authorizedDocsCount;
        let totalCount = projectChanged ? 0 : ctx.totalProjectDocs;

        if (accessRes.status === 'fulfilled' && accessRes.value.ok) {
            try {
                const accessData = await accessRes.value.json();
                if (seq !== hydrateSeq) return;
                const docsArr = Array.isArray(accessData?.docs)
                    ? accessData.docs
                    : (Array.isArray(accessData?.items)
                        ? accessData.items
                        : (Array.isArray(accessData?.documents) ? accessData.documents : null));
                const parsedAuth = accessData?.authorized_docs_count ?? accessData?.authorized_count ?? accessData?.count ?? (docsArr ? docsArr.length : null);
                const parsedTotal = accessData?.total_project_docs ?? accessData?.total_docs ?? accessData?.total ?? parsedAuth;
                if (parsedAuth !== null && parsedAuth !== undefined) authCount = Number(parsedAuth) || 0;
                if (parsedTotal !== null && parsedTotal !== undefined) totalCount = Number(parsedTotal) || 0;
            } catch (_) {
                // Ignore malformed payload
            }
        }

        let setsList = [];
        let activeSetIdFromMeta = null;
        if (setsRes.status === 'fulfilled' && setsRes.value.ok) {
            try {
                const setsData = await setsRes.value.json();
                if (seq !== hydrateSeq) return;
                const rawArr = Array.isArray(setsData?.working_sets)
                    ? setsData.working_sets
                    : (Array.isArray(setsData?.items) ? setsData.items : (Array.isArray(setsData) ? setsData : []));
                setsList = rawArr.map(normalizeWorkingSet).filter(Boolean);
                activeSetIdFromMeta = setsData?.active_working_set_id ? String(setsData.active_working_set_id) : null;
            } catch (_) {
                // Ignore malformed payload
            }
        }

        if (seq !== hydrateSeq) return;

        state.workingSets = setsList;
        const activeSet = setsList.find(s => s.isActive || (activeSetIdFromMeta && s.id === activeSetIdFromMeta)) || null;

        if (activeSet) {
            PBWorkbench.setDocScope({
                workingSetId: activeSet.id,
                workingSetName: activeSet.name,
                selectedDocKeys: activeSet.docKeys,
                authorizedDocsCount: authCount,
                totalProjectDocs: totalCount,
                revokedCount: activeSet.revokedCount
            });
            state.draftSelectedKeys = new Set(activeSet.docKeys);
        } else if (projectChanged) {
            PBWorkbench.setDocScope({
                workingSetId: null,
                workingSetName: '',
                selectedDocKeys: [],
                authorizedDocsCount: authCount,
                totalProjectDocs: totalCount,
                revokedCount: 0
            });
            state.draftSelectedKeys.clear();
        } else {
            PBWorkbench.setDocScope({
                authorizedDocsCount: authCount,
                totalProjectDocs: totalCount
            });
        }
    } catch (_) {
        // Gracefully silent when unauthenticated or endpoints not mounted
    } finally {
        if (seq === hydrateSeq) {
            renderPill();
        }
    }
}

async function runDiscoverSearch() {
    const ctx = PBWorkbench.getContext();
    const projectId = ctx.projectId || 'default';
    const branch = ctx.branch && ctx.branch !== '%' ? ctx.branch : 'main';
    const groupsArr = Array.from(state.docGroups);
    const folderPrefixVal = state.folderPrefix.trim() || null;
    const hasCriteria = groupsArr.length > 0 || Boolean(state.docRole) || Boolean(folderPrefixVal);

    state.discoverLoading = true;
    state.discoverError = '';
    renderModalBody();

    try {
        const discoverReq = PBWorkbench.apiFetch('/dms/discover', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                project_id: projectId,
                branch,
                query: state.query.trim(),
                doc_group: groupsArr.length === 1 ? groupsArr[0] : null,
                doc_groups: groupsArr.length > 0 ? groupsArr : null,
                doc_role: state.docRole || null,
                folder_prefix: folderPrefixVal,
                limit: 30
            })
        });

        let accessPromise = null;
        if (hasCriteria) {
            const accessParams = new URLSearchParams({ project_id: projectId, branch });
            groupsArr.forEach(g => accessParams.append('doc_groups', g));
            if (state.docRole) accessParams.set('doc_role', state.docRole);
            if (folderPrefixVal) accessParams.set('folder_prefix', folderPrefixVal);
            accessPromise = PBWorkbench.apiFetch(`/dms/my-accessible-docs?${accessParams.toString()}`, { silentAuth: true });
        }

        const [res, accessRes] = await Promise.all([
            discoverReq,
            accessPromise ? accessPromise.catch(() => null) : Promise.resolve(null)
        ]);
        if (!res.ok) {
            throw new Error(await PBWorkbench.extractApiError(res, `Discovery failed (${res.status})`));
        }
        const data = await res.json();
        const rawMatches = Array.isArray(data?.matches)
            ? data.matches
            : (Array.isArray(data?.results) ? data.results : (Array.isArray(data?.documents) ? data.documents : (Array.isArray(data?.items) ? data.items : [])));
        state.discoverMatches = rawMatches;

        if (accessRes && accessRes.ok) {
            try {
                const accessData = await accessRes.json();
                const filteredCnt = accessData?.filtered_docs_count ?? (Array.isArray(accessData?.documents) ? accessData.documents.length : null);
                state.filteredAccessibleCount = filteredCnt !== null && filteredCnt !== undefined ? Number(filteredCnt) || 0 : null;
            } catch (_) {
                state.filteredAccessibleCount = null;
            }
        } else {
            state.filteredAccessibleCount = null;
        }

        const searched = data?.searched_docs_count ?? data?.authorized_docs_count ?? data?.authorized_count ?? ctx.authorizedDocsCount;
        const total = data?.total_project_docs ?? data?.total_docs ?? ctx.totalProjectDocs ?? searched;
        state.discoverSearchedCount = Number(searched) || 0;
        state.discoverTotalCount = Number(total) || 0;

        if (data?.authorized_docs_count !== undefined || data?.total_project_docs !== undefined) {
            PBWorkbench.setDocScope({
                authorizedDocsCount: Number(data?.authorized_docs_count ?? ctx.authorizedDocsCount) || 0,
                totalProjectDocs: Number(data?.total_project_docs ?? ctx.totalProjectDocs) || 0
            });
        }
    } catch (err) {
        state.discoverError = err?.message || 'Could not search documents.';
        state.discoverMatches = [];
        state.filteredAccessibleCount = null;
    } finally {
        state.discoverLoading = false;
        renderModalBody();
    }
}

async function fetchWorkingSets() {
    const ctx = PBWorkbench.getContext();
    state.setsLoading = true;
    state.setsError = '';
    renderModalBody();

    try {
        const params = new URLSearchParams({ project_id: ctx.projectId || 'default' });
        const data = await PBWorkbench.apiJson(`/dms/working-sets?${params.toString()}`);
        const rawArr = Array.isArray(data?.working_sets)
            ? data.working_sets
            : (Array.isArray(data?.items) ? data.items : (Array.isArray(data) ? data : []));
        state.workingSets = rawArr.map(normalizeWorkingSet).filter(Boolean);
    } catch (err) {
        state.setsError = err?.message || 'Failed to load working sets.';
    } finally {
        state.setsLoading = false;
        renderModalBody();
    }
}

async function fetchAclData() {
    if (!isAclManager()) return;
    const ctx = PBWorkbench.getContext();
    const projectId = ctx.projectId || 'default';
    state.aclLoading = true;
    state.aclError = '';
    renderModalBody();

    try {
        const params = new URLSearchParams({ project_id: projectId });
        const [policyRes, aclRes] = await Promise.allSettled([
            PBWorkbench.apiJson(`/dms/governance-policy?${params.toString()}`),
            PBWorkbench.apiJson(`/dms/acl?${params.toString()}`)
        ]);

        if (policyRes.status === 'fulfilled') {
            const pol = policyRes.value?.policy || policyRes.value || {};
            state.enforceDocAcl = Boolean(pol.enforce_doc_acl);
        }
        if (aclRes.status === 'fulfilled') {
            const rawRules = Array.isArray(aclRes.value?.rules)
                ? aclRes.value.rules
                : (Array.isArray(aclRes.value?.items) ? aclRes.value.items : (Array.isArray(aclRes.value) ? aclRes.value : []));
            state.aclRules = rawRules;
        } else {
            throw aclRes.reason || new Error('Failed to load ACL rules.');
        }
    } catch (err) {
        state.aclError = err?.message || 'Failed to load ACL configuration.';
    } finally {
        state.aclLoading = false;
        renderModalBody();
    }
}

function renderDiscoverTabHtml() {
    const ctx = PBWorkbench.getContext();
    const isEn = getPickerLocale() === 'en';
    const searchedCount = state.discoverSearchedCount ?? ctx.authorizedDocsCount ?? 0;
    const totalCount = state.discoverTotalCount ?? ctx.totalProjectDocs ?? searchedCount;
    const hasFilter = state.docGroups.size > 0 || Boolean(state.docRole) || Boolean(state.folderPrefix.trim());
    const filterSummary = getScopedFilterSummary();

    const groups = getTaxonomyGroups(state.taxonomy);
    const groupChipsHtml = [
        `<button type="button" class="doc-scope-group-chip${state.docGroups.size === 0 ? ' is-active' : ''}" data-ds-group="" aria-pressed="${state.docGroups.size === 0 ? 'true' : 'false'}">${esc(isEn ? 'All groups' : 'Tất cả nhóm')}</button>`,
        ...groups.map((g) => {
            const active = state.docGroups.has(g.id);
            const title = `${g.id} · ${isEn ? g.label_en : g.label_vi}`;
            return `<button type="button" class="doc-scope-group-chip${active ? ' is-active' : ''}" data-ds-group="${esc(g.id)}" aria-pressed="${active ? 'true' : 'false'}" title="${esc(title)}">${esc(formatGroupChipLabel(g))}</button>`;
        }),
        hasFilter
            ? `<button type="button" class="doc-scope-group-chip is-clear" id="btnDsClearFilters">${esc(isEn ? 'Clear filters' : 'Xóa bộ lọc')}</button>`
            : ''
    ].join('');

    const roleOptions = buildFilteredRoleOptionsHtml(state.docRole, state.taxonomy, state.docGroups);

    const folderSuggestions = Array.from(new Set([
        ...groups.map(g => g.folder_path || `/${g.id}`),
        ...(state.knownFolders || []).map(f => String(f?.folder_path || '').trim()).filter(Boolean)
    ])).filter(fp => fp && fp !== '/').sort();
    const folderDatalistHtml = `<datalist id="dsKnownFoldersList">${folderSuggestions.map(fp => `<option value="${esc(fp)}"></option>`).join('')}</datalist>`;

    let matchesHtml = '';
    if (state.discoverLoading) {
        matchesHtml = `<div class="placeholder-item"><i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> ${esc(isEn ? 'Searching documents...' : 'Đang tìm tài liệu...')}</div>`;
    } else if (state.discoverError) {
        matchesHtml = `<div class="status-tag danger">${esc(state.discoverError)}</div>`;
    } else if (state.discoverMatches.length === 0) {
        matchesHtml = `<div class="placeholder-item">${isEn
            ? 'Enter keywords or filter by doc_group / role / folder prefix, then click <strong>Search</strong>.'
            : 'Nhập từ khóa hoặc chọn <strong>Nhóm tài liệu</strong> / role / folder rồi nhấn <strong>Tìm kiếm</strong> để lọc tập tài liệu phù hợp.'}</div>`;
    } else {
        matchesHtml = state.discoverMatches.map((item) => {
            const docKey = String(item.doc_key || '');
            const versionTag = formatVersionTag(item.version);
            const keyVersion = versionTag ? `${docKey}@${versionTag}` : docKey;
            const title = item.title || docKey || 'Untitled Document';
            const folderPath = item.folder_path || '/';
            const docGroup = String(item.doc_group || resolveDocGroupFromTaxonomy(item.doc_role, state.taxonomy) || '11-general');
            const groupBadgeLabel = formatGroupShortBadge(docGroup, state.taxonomy);
            const rawPct = item.relevance_pct ?? (typeof item.score === 'number' ? Math.round(item.score * 100) : (typeof item.relevance === 'number' ? Math.round(item.relevance * 100) : 0));
            const pct = Math.max(0, Math.min(100, Number(rawPct) || 0));
            const unitTitles = Array.isArray(item.matched_unit_titles) ? item.matched_unit_titles : [];
            const snippet = item.matched_snippet || item.snippet || '';
            const checked = state.draftSelectedKeys.has(docKey);

            return `
                <label class="doc-scope-match-card ${checked ? 'is-selected' : ''}">
                    <input type="checkbox" class="doc-scope-match-cb" data-doc-key="${esc(docKey)}" ${checked ? 'checked' : ''} style="margin-top:0.22rem;">
                    <div class="doc-scope-match-main">
                        <div class="doc-scope-match-top">
                            <span class="doc-scope-match-title">${esc(title)}</span>
                            ${(pct > 0 || state.query.trim()) ? `
                                <div class="doc-scope-rel-wrap" title="Relevance ${esc(pct)}%">
                                    <div class="doc-scope-rel-bar"><div class="doc-scope-rel-fill" style="width:${esc(pct)}%;"></div></div>
                                    <span class="mono-num" style="font-size:0.74rem;font-weight:600;">${esc(pct)}%</span>
                                </div>
                            ` : `<span class="status-tag muted" style="font-size:0.71rem;">${esc(isEn ? 'Available' : 'Sẵn có')}</span>`}
                        </div>
                        <div class="doc-scope-match-meta">
                            <span class="status-tag info code-font">${esc(keyVersion)}</span>
                            <span class="doc-scope-group-badge" data-doc-group="${esc(docGroup)}" title="${esc(docGroup)}">${esc(groupBadgeLabel)}</span>
                            ${item.doc_role ? `<span class="status-tag muted">${esc(item.doc_role)}</span>` : ''}
                            <span class="code-font"><i class="fa-regular fa-folder-open" aria-hidden="true"></i> ${esc(folderPath)}</span>
                        </div>
                        ${unitTitles.length > 0 ? `
                            <div class="doc-scope-unit-chips">
                                ${unitTitles.map(ut => `<span class="doc-scope-chip">${esc(ut)}</span>`).join('')}
                            </div>
                        ` : ''}
                        ${snippet ? `<div class="doc-scope-snippet">${esc(snippet)}</div>` : ''}
                    </div>
                </label>
            `;
        }).join('');
    }

    const selectedCount = state.draftSelectedKeys.size;
    const matchCount = state.discoverMatches.length;
    const filterCountNote = state.filteredAccessibleCount !== null && hasFilter
        ? ` · ${esc(isEn ? 'Matching scope' : 'Khớp bộ lọc')}: <strong>${esc(state.filteredAccessibleCount)}</strong>`
        : '';

    return `
        <div class="doc-scope-group-chips-row" role="group" aria-label="${esc(isEn ? 'Filter by document group' : 'Lọc theo nhóm tài liệu (doc_group)')}">
            <span class="doc-scope-group-chips-label">${esc(isEn ? 'Doc Groups:' : 'Nhóm tài liệu:')}</span>
            ${groupChipsHtml}
        </div>

        <form id="docScopeDiscoverForm" class="doc-scope-filter-grid">
            <div>
                <label for="dsQueryInput">${esc(isEn ? 'Search Keywords' : 'Từ khóa tìm kiếm')}</label>
                <input type="text" id="dsQueryInput" value="${esc(state.query)}" placeholder="${esc(isEn ? 'Search title, requirements, module...' : 'Tìm theo tên, yêu cầu, module...')}">
            </div>
            <div>
                <label for="dsRoleSelect">${esc(isEn ? 'Doc Role' : 'Loại tài liệu (doc_role)')}</label>
                <select id="dsRoleSelect">${roleOptions}</select>
            </div>
            <div>
                <label for="dsFolderInput">${esc(isEn ? 'Folder Prefix' : 'Thư mục (folder_prefix)')}</label>
                <input type="text" id="dsFolderInput" list="dsKnownFoldersList" value="${esc(state.folderPrefix)}" placeholder="/05-testing-qa">
                ${folderDatalistHtml}
            </div>
            <div>
                <button type="submit" class="btn btn-primary btn-sm" id="btnDsDiscoverSubmit">
                    <i class="fa-solid fa-magnifying-glass" aria-hidden="true"></i> ${esc(isEn ? 'Search' : 'Tìm kiếm')}
                </button>
            </div>
        </form>

        <div class="doc-scope-toolbar">
            <span>${isEn ? 'Searching' : 'Đang tìm trên'} <strong>${esc(searchedCount)} / ${esc(totalCount)}</strong> ${isEn ? 'accessible docs' : 'tài liệu bạn có quyền'}${filterCountNote}${filterSummary ? ` <span class="code-font">(${esc(filterSummary)})</span>` : ''}</span>
            <div class="doc-scope-toolbar-actions">
                <button type="button" class="btn btn-secondary btn-sm" id="btnDsSelectAll" ${matchCount === 0 ? 'disabled' : ''}>${esc(isEn ? `Select All (${matchCount})` : `Chọn tất cả (${matchCount})`)}</button>
                <button type="button" class="btn btn-secondary btn-sm" id="btnDsSelectTop5">${esc(isEn ? 'Top 5' : 'Chọn Top 5')}</button>
                <button type="button" class="btn btn-secondary btn-sm" id="btnDsSelectTop10">${esc(isEn ? 'Top 10' : 'Chọn Top 10')}</button>
                <button type="button" class="btn btn-secondary btn-sm" id="btnDsDeselectAll">${esc(isEn ? 'Deselect' : 'Bỏ chọn')}</button>
                <span class="status-tag info mono-num">${esc(isEn ? 'Selected' : 'Đã chọn')}: ${esc(selectedCount)}</span>
            </div>
        </div>

        <div class="doc-scope-match-list">${matchesHtml}</div>

        <div class="doc-scope-footer-actions">
            <button type="button" class="btn btn-secondary btn-sm" id="btnDsApplyAdhoc" ${selectedCount === 0 ? 'disabled' : ''}>
                🎯 ${esc(isEn ? 'Apply Now (Ad-hoc Focus)' : 'Áp dụng ngay (Ad-hoc Focus)')}
            </button>
            <div class="doc-scope-save-row">
                <input type="text" id="dsWorkingSetNameInput" placeholder="${esc(isEn ? 'Working Set name (e.g. QA + Client Q&A)' : 'Tên Working Set (vd: QA + Hỏi đáp KH)')}">
                <button type="button" class="btn btn-primary btn-sm" id="btnDsSaveWorkingSet" ${selectedCount === 0 ? 'disabled' : ''}>
                    ${esc(isEn ? 'Save & Activate Working Set' : 'Lưu & Kích hoạt Working Set')}
                </button>
            </div>
        </div>
    `;
}

function renderSetsTabHtml() {
    const ctx = PBWorkbench.getContext();
    if (state.setsLoading) {
        return `<div class="placeholder-item"><i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> Đang tải danh sách Working Sets...</div>`;
    }
    if (state.setsError) {
        return `<div class="status-tag danger">${esc(state.setsError)}</div>`;
    }
    if (state.workingSets.length === 0) {
        return `
            <div class="placeholder-item">
                Chưa có Working Set nào cho project <strong>${esc(ctx.projectId || 'default')}</strong>. Hãy chọn tài liệu ở tab <strong>Tìm &amp; Chọn nhanh</strong> để lưu.
            </div>
        `;
    }

    const cards = state.workingSets.map(ws => {
        const isCurrent = ws.isActive || (ctx.workingSetId && ctx.workingSetId === ws.id);
        return `
            <div class="doc-scope-set-card ${isCurrent ? 'is-active' : ''}">
                <div style="min-width:0;flex:1 1 240px;">
                    <div style="display:flex;align-items:center;gap:0.45rem;flex-wrap:wrap;">
                        <strong style="font-size:0.92rem;">${esc(ws.name)}</strong>
                        ${isCurrent ? `<span class="status-tag success">Active</span>` : ''}
                        <span class="status-tag info mono-num">${esc(ws.effectiveDocsCount)} docs</span>
                        ${ws.revokedCount > 0 ? `<span class="doc-scope-amber-warn">⚠️ ${esc(ws.revokedCount)} tài liệu đã bị thu hồi quyền</span>` : ''}
                    </div>
                    ${ws.description ? `<div style="font-size:0.78rem;color:var(--text-muted);margin-top:0.2rem;">${esc(ws.description)}</div>` : ''}
                </div>
                <div style="display:flex;align-items:center;gap:0.4rem;flex-wrap:wrap;">
                    ${isCurrent
                        ? `<button type="button" class="btn btn-secondary btn-sm" data-ws-action="deactivate" data-ws-id="${esc(ws.id)}">Deactivate</button>`
                        : `<button type="button" class="btn btn-primary btn-sm" data-ws-action="activate" data-ws-id="${esc(ws.id)}">Activate</button>`
                    }
                    <button type="button" class="btn btn-secondary btn-sm" data-ws-action="delete" data-ws-id="${esc(ws.id)}" title="Delete Working Set" style="color:var(--danger);">
                        Delete
                    </button>
                </div>
            </div>
        `;
    }).join('');

    return `
        <div style="display:flex;align-items:center;justify-content:space-between;gap:0.5rem;">
            <span style="font-size:0.82rem;color:var(--text-muted);">Quản lý các bộ tài liệu tập trung của bạn</span>
            <button type="button" class="btn btn-secondary btn-sm" id="btnDsRefreshSets">
                <i class="fa-solid fa-rotate" aria-hidden="true"></i> Refresh
            </button>
        </div>
        <div class="doc-scope-sets-list">${cards}</div>
    `;
}

function renderAclTabHtml() {
    if (!isAclManager()) {
        return `<div class="status-tag danger">Permission denied: ACL Manager is restricted to admin and pm users.</div>`;
    }

    const rulesHtml = state.aclLoading
        ? `<div class="placeholder-item"><i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> Loading ACL rules...</div>`
        : state.aclError
            ? `<div class="status-tag danger">${esc(state.aclError)}</div>`
            : state.aclRules.length === 0
                ? `<div class="placeholder-item">Chưa có ACL rule nào cho project này.</div>`
                : state.aclRules.map(rule => {
                    const id = String(rule.id ?? rule.rule_id ?? '');
                    const effect = String(rule.effect || 'allow').toLowerCase();
                    const effectCls = effect === 'deny' ? 'danger' : 'success';
                    return `
                        <div class="doc-scope-acl-row">
                            <div style="display:flex;align-items:center;gap:0.45rem;flex-wrap:wrap;font-size:0.82rem;">
                                <span class="status-tag ${esc(effectCls)}">${esc(effect.toUpperCase())}</span>
                                <span class="status-tag info">${esc(rule.access_level || 'read')}</span>
                                <span class="code-font"><strong>${esc(rule.subject_type || 'user')}</strong>:${esc(rule.subject_value || '*')}</span>
                                <span>→</span>
                                <span class="code-font"><strong>${esc(rule.target_type || 'doc_key')}</strong>:${esc(rule.target_value || '*')}</span>
                            </div>
                            <button type="button" class="btn btn-secondary btn-sm" data-acl-revoke="${esc(id)}" style="color:var(--danger);">
                                Revoke
                            </button>
                        </div>
                    `;
                }).join('');

    return `
        <div class="doc-scope-policy-banner">
            <div>
                <strong style="font-size:0.88rem;">Enforce Document-Level ACL (<code>enforce_doc_acl</code>)</strong>
                <div style="font-size:0.76rem;color:var(--text-muted);">Khi bật, người dùng chỉ nhìn thấy và tìm kiếm trên các tài liệu được cấp quyền.</div>
            </div>
            <label style="display:inline-flex;align-items:center;gap:0.45rem;cursor:pointer;font-weight:600;font-size:0.84rem;">
                <input type="checkbox" id="dsToggleEnforceAcl" ${state.enforceDocAcl ? 'checked' : ''} ${state.policySaving ? 'disabled' : ''}>
                <span>${state.enforceDocAcl ? 'Enabled' : 'Disabled'}</span>
            </label>
        </div>

        <form id="docScopeAclForm" class="doc-scope-acl-form">
            <div>
                <label for="dsAclSubjectType">Subject Type</label>
                <select id="dsAclSubjectType">
                    <option value="user">user</option>
                    <option value="persona">persona</option>
                    <option value="role">role</option>
                    <option value="group">group</option>
                </select>
            </div>
            <div>
                <label for="dsAclSubjectValue">Subject Value</label>
                <input type="text" id="dsAclSubjectValue" required placeholder="username / client / ba">
            </div>
            <div>
                <label for="dsAclTargetType">Target Type</label>
                <select id="dsAclTargetType">
                    <option value="doc_key">doc_key</option>
                    <option value="folder_prefix">folder_prefix</option>
                    <option value="doc_role">doc_role</option>
                    <option value="project">project</option>
                </select>
            </div>
            <div>
                <label for="dsAclTargetValue">Target Value</label>
                <input type="text" id="dsAclTargetValue" required placeholder="doc-key or /folder/">
            </div>
            <div>
                <label for="dsAclEffect">Effect</label>
                <select id="dsAclEffect">
                    <option value="allow">allow</option>
                    <option value="deny">deny</option>
                </select>
            </div>
            <div>
                <label for="dsAclAccessLevel">Access Level</label>
                <select id="dsAclAccessLevel">
                    <option value="read">read</option>
                    <option value="discover">discover</option>
                    <option value="write">write</option>
                </select>
            </div>
            <div>
                <button type="submit" class="btn btn-primary btn-sm" id="btnDsGrantAcl">Grant Rule</button>
            </div>
        </form>

        <div class="doc-scope-acl-list">${rulesHtml}</div>
    `;
}

function bindModalEvents(dlg) {
    const btnClose = dlg.querySelector('#btnDsDialogClose');
    if (btnClose) btnClose.addEventListener('click', () => dlg.close());

    dlg.querySelectorAll('[data-ds-tab]').forEach(btn => {
        btn.addEventListener('click', () => {
            const nextTab = btn.getAttribute('data-ds-tab');
            if (!nextTab || nextTab === activeTab) return;
            if (nextTab === 'acl' && !isAclManager()) return;
            activeTab = nextTab;
            renderModalBody();
            if (activeTab === 'sets') fetchWorkingSets();
            if (activeTab === 'acl') fetchAclData();
        });
    });

    // Tab 1 events
    dlg.querySelectorAll('[data-ds-group]').forEach(btn => {
        btn.addEventListener('click', () => {
            const gid = String(btn.getAttribute('data-ds-group') || '').trim();
            if (!gid) {
                state.docGroups.clear();
            } else if (state.docGroups.has(gid)) {
                state.docGroups.delete(gid);
            } else {
                state.docGroups.add(gid);
            }
            if (state.docRole && state.docGroups.size > 0) {
                const roleGrp = resolveDocGroupFromTaxonomy(state.docRole, state.taxonomy);
                if (!state.docGroups.has(roleGrp)) {
                    state.docRole = '';
                }
            }
            runDiscoverSearch();
        });
    });

    const btnClearFilters = dlg.querySelector('#btnDsClearFilters');
    if (btnClearFilters) {
        btnClearFilters.addEventListener('click', () => {
            state.docGroups.clear();
            state.docRole = '';
            state.folderPrefix = '';
            runDiscoverSearch();
        });
    }

    const discoverForm = dlg.querySelector('#docScopeDiscoverForm');
    if (discoverForm) {
        const qInput = dlg.querySelector('#dsQueryInput');
        const roleSelect = dlg.querySelector('#dsRoleSelect');
        const folderInput = dlg.querySelector('#dsFolderInput');
        if (qInput) qInput.addEventListener('input', (e) => { state.query = e.target.value; });
        if (roleSelect) roleSelect.addEventListener('change', (e) => {
            state.docRole = e.target.value;
            runDiscoverSearch();
        });
        if (folderInput) folderInput.addEventListener('input', (e) => { state.folderPrefix = e.target.value; });
        discoverForm.addEventListener('submit', (e) => {
            e.preventDefault();
            runDiscoverSearch();
        });
    }

    dlg.querySelectorAll('.doc-scope-match-cb').forEach(cb => {
        cb.addEventListener('change', (e) => {
            const key = e.target.getAttribute('data-doc-key');
            if (!key) return;
            if (e.target.checked) {
                state.draftSelectedKeys.add(key);
            } else {
                state.draftSelectedKeys.delete(key);
            }
            renderModalBody();
        });
    });

    const selectTopN = (n) => {
        state.draftSelectedKeys.clear();
        state.discoverMatches.slice(0, n).forEach(m => {
            if (m?.doc_key) state.draftSelectedKeys.add(String(m.doc_key));
        });
        renderModalBody();
    };
    const btnSelectAll = dlg.querySelector('#btnDsSelectAll');
    if (btnSelectAll) btnSelectAll.addEventListener('click', () => selectTopN(state.discoverMatches.length));
    const btnTop5 = dlg.querySelector('#btnDsSelectTop5');
    if (btnTop5) btnTop5.addEventListener('click', () => selectTopN(5));
    const btnTop10 = dlg.querySelector('#btnDsSelectTop10');
    if (btnTop10) btnTop10.addEventListener('click', () => selectTopN(10));
    const btnDeselect = dlg.querySelector('#btnDsDeselectAll');
    if (btnDeselect) {
        btnDeselect.addEventListener('click', () => {
            state.draftSelectedKeys.clear();
            renderModalBody();
        });
    }

    const btnAdhoc = dlg.querySelector('#btnDsApplyAdhoc');
    if (btnAdhoc) {
        btnAdhoc.addEventListener('click', () => {
            const keys = Array.from(state.draftSelectedKeys);
            if (keys.length === 0) return;
            PBWorkbench.setDocScope({
                workingSetId: null,
                workingSetName: 'Ad-hoc Focus',
                selectedDocKeys: keys,
                revokedCount: 0
            });
            PBWorkbench.showToast(`Applied ad-hoc focus (${keys.length} docs)`, 'success', 2500);
            dlg.close();
        });
    }

    const btnSaveSet = dlg.querySelector('#btnDsSaveWorkingSet');
    if (btnSaveSet) {
        btnSaveSet.addEventListener('click', async () => {
            const nameInput = dlg.querySelector('#dsWorkingSetNameInput');
            const name = (nameInput?.value || '').trim();
            const keys = Array.from(state.draftSelectedKeys);
            if (!name) {
                PBWorkbench.showToast('Vui lòng nhập tên Working Set.', 'warning');
                if (nameInput) nameInput.focus();
                return;
            }
            if (keys.length === 0) return;

            btnSaveSet.disabled = true;
            try {
                const ctx = PBWorkbench.getContext();
                const created = await PBWorkbench.apiJson('/dms/working-sets', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        project_id: ctx.projectId || 'default',
                        name,
                        doc_keys: keys,
                        activate: true
                    })
                });
                const ws = normalizeWorkingSet(created?.working_set || created);
                PBWorkbench.setDocScope({
                    workingSetId: ws?.id || null,
                    workingSetName: ws?.name || name,
                    selectedDocKeys: ws?.docKeys?.length ? ws.docKeys : keys,
                    revokedCount: ws?.revokedCount || 0
                });
                PBWorkbench.showToast(`Saved & activated working set "${name}"`, 'success', 2800);
                dlg.close();
            } catch (err) {
                PBWorkbench.showToast(err?.message || 'Failed to save working set.', 'error');
                btnSaveSet.disabled = false;
            }
        });
    }

    // Tab 2 events
    const btnRefreshSets = dlg.querySelector('#btnDsRefreshSets');
    if (btnRefreshSets) btnRefreshSets.addEventListener('click', () => fetchWorkingSets());

    dlg.querySelectorAll('[data-ws-action]').forEach(btn => {
        btn.addEventListener('click', async () => {
            const action = btn.getAttribute('data-ws-action');
            const id = btn.getAttribute('data-ws-id');
            if (!id) return;
            const ctx = PBWorkbench.getContext();
            const targetSet = state.workingSets.find(s => s.id === id);

            btn.disabled = true;
            try {
                if (action === 'activate') {
                    const res = await PBWorkbench.apiJson(`/dms/working-sets/${encodeURIComponent(id)}/activate`, {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ project_id: ctx.projectId || 'default' })
                    });
                    const ws = normalizeWorkingSet(res?.working_set || res) || targetSet;
                    PBWorkbench.setDocScope({
                        workingSetId: ws?.id || id,
                        workingSetName: ws?.name || targetSet?.name || 'Working Set',
                        selectedDocKeys: ws?.docKeys || targetSet?.docKeys || [],
                        revokedCount: ws?.revokedCount ?? targetSet?.revokedCount ?? 0
                    });
                    if (ws?.docKeys) state.draftSelectedKeys = new Set(ws.docKeys);
                    PBWorkbench.showToast(`Activated "${ws?.name || 'Working Set'}"`, 'success', 2500);
                    await fetchWorkingSets();
                } else if (action === 'deactivate') {
                    await PBWorkbench.apiFetch(`/dms/working-sets/${encodeURIComponent(id)}/deactivate`, {
                        method: 'POST',
                        silentAuth: true
                    });
                    PBWorkbench.clearDocScope();
                    state.draftSelectedKeys.clear();
                    PBWorkbench.showToast('Working set deactivated.', 'info', 2200);
                    await fetchWorkingSets();
                } else if (action === 'delete') {
                    const ok = await PBWorkbench.confirmAction({
                        title: 'Delete Working Set',
                        message: `Delete working set "${targetSet?.name || id}"?`,
                        confirmLabel: 'Delete'
                    });
                    if (!ok) {
                        btn.disabled = false;
                        return;
                    }
                    await PBWorkbench.apiJson(`/dms/working-sets/${encodeURIComponent(id)}`, {
                        method: 'DELETE'
                    });
                    if (ctx.workingSetId === id) {
                        PBWorkbench.clearDocScope();
                        state.draftSelectedKeys.clear();
                    }
                    PBWorkbench.showToast('Working set deleted.', 'success', 2200);
                    await fetchWorkingSets();
                }
            } catch (err) {
                PBWorkbench.showToast(err?.message || `Failed to ${action} working set.`, 'error');
                btn.disabled = false;
            }
        });
    });

    // Tab 3 events (ACL Manager)
    const toggleAcl = dlg.querySelector('#dsToggleEnforceAcl');
    if (toggleAcl) {
        toggleAcl.addEventListener('change', async (e) => {
            const nextVal = Boolean(e.target.checked);
            const ctx = PBWorkbench.getContext();
            state.policySaving = true;
            renderModalBody();
            try {
                await PBWorkbench.apiJson('/dms/governance-policy', {
                    method: 'PUT',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        project_id: ctx.projectId || 'default',
                        enforce_doc_acl: nextVal
                    })
                });
                state.enforceDocAcl = nextVal;
                PBWorkbench.showToast(`enforce_doc_acl ${nextVal ? 'enabled' : 'disabled'}`, 'success', 2500);
            } catch (err) {
                PBWorkbench.showToast(err?.message || 'Failed to update ACL enforcement policy.', 'error');
            } finally {
                state.policySaving = false;
                renderModalBody();
            }
        });
    }

    const aclForm = dlg.querySelector('#docScopeAclForm');
    if (aclForm) {
        aclForm.addEventListener('submit', async (e) => {
            e.preventDefault();
            const ctx = PBWorkbench.getContext();
            const payload = {
                project_id: ctx.projectId || 'default',
                subject_type: dlg.querySelector('#dsAclSubjectType')?.value || 'user',
                subject_value: (dlg.querySelector('#dsAclSubjectValue')?.value || '').trim(),
                target_type: dlg.querySelector('#dsAclTargetType')?.value || 'doc_key',
                target_value: (dlg.querySelector('#dsAclTargetValue')?.value || '').trim(),
                effect: dlg.querySelector('#dsAclEffect')?.value || 'allow',
                access_level: dlg.querySelector('#dsAclAccessLevel')?.value || 'read'
            };
            if (!payload.subject_value || !payload.target_value) {
                PBWorkbench.showToast('Subject value and target value are required.', 'warning');
                return;
            }
            const btn = dlg.querySelector('#btnDsGrantAcl');
            if (btn) btn.disabled = true;
            try {
                await PBWorkbench.apiJson('/dms/acl', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(payload)
                });
                PBWorkbench.showToast('ACL rule granted.', 'success', 2400);
                await fetchAclData();
            } catch (err) {
                PBWorkbench.showToast(err?.message || 'Failed to grant ACL rule.', 'error');
                if (btn) btn.disabled = false;
            }
        });
    }

    dlg.querySelectorAll('[data-acl-revoke]').forEach(btn => {
        btn.addEventListener('click', async () => {
            const ruleId = btn.getAttribute('data-acl-revoke');
            if (!ruleId) return;
            btn.disabled = true;
            try {
                await PBWorkbench.apiJson(`/dms/acl/${encodeURIComponent(ruleId)}`, {
                    method: 'DELETE'
                });
                PBWorkbench.showToast('ACL rule revoked.', 'success', 2200);
                await fetchAclData();
            } catch (err) {
                PBWorkbench.showToast(err?.message || 'Failed to revoke ACL rule.', 'error');
                btn.disabled = false;
            }
        });
    });
}

function renderModalBody() {
    const dlg = getOrCreateDialog();
    const ctx = PBWorkbench.getContext();
    const showAclTab = isAclManager();
    if (activeTab === 'acl' && !showAclTab) {
        activeTab = 'discover';
    }

    let bodyHtml = '';
    if (activeTab === 'discover') {
        bodyHtml = renderDiscoverTabHtml();
    } else if (activeTab === 'sets') {
        bodyHtml = renderSetsTabHtml();
    } else if (activeTab === 'acl') {
        bodyHtml = renderAclTabHtml();
    }

    dlg.innerHTML = `
        <div class="dialog-header" style="display:flex;align-items:center;justify-content:space-between;gap:0.75rem;">
            <div>
                <h3 id="docScopeDialogTitle" style="margin:0;font-size:1.05rem;">🎯 Document Focus &amp; Working Sets</h3>
                <div style="font-size:0.76rem;color:var(--text-muted);">Project: <span class="code-font">${esc(ctx.projectId || 'default')}</span></div>
            </div>
            <button type="button" id="btnDsDialogClose" class="btn-icon-only" aria-label="Close dialog">
                <i class="fa-solid fa-xmark" aria-hidden="true"></i>
            </button>
        </div>
        <div class="doc-scope-tabs" role="tablist">
            <button type="button" role="tab" class="doc-scope-tab-btn ${activeTab === 'discover' ? 'active' : ''}" data-ds-tab="discover" aria-selected="${activeTab === 'discover' ? 'true' : 'false'}">
                🔍 Tìm &amp; Chọn nhanh
            </button>
            <button type="button" role="tab" class="doc-scope-tab-btn ${activeTab === 'sets' ? 'active' : ''}" data-ds-tab="sets" aria-selected="${activeTab === 'sets' ? 'true' : 'false'}">
                📁 Bộ tài liệu của tôi
            </button>
            ${showAclTab ? `
                <button type="button" role="tab" class="doc-scope-tab-btn ${activeTab === 'acl' ? 'active' : ''}" data-ds-tab="acl" aria-selected="${activeTab === 'acl' ? 'true' : 'false'}">
                    🔐 Phân quyền Tài liệu
                </button>
            ` : ''}
        </div>
        <div class="doc-scope-body">${bodyHtml}</div>
    `;

    bindModalEvents(dlg);
}

export async function openModal(tab = null) {
    injectStyles();
    if (tab && (tab === 'discover' || tab === 'sets' || (tab === 'acl' && isAclManager()))) {
        activeTab = tab;
    }
    const ctx = PBWorkbench.getContext();
    if (Array.isArray(ctx.selectedDocKeys) && ctx.selectedDocKeys.length > 0 && state.draftSelectedKeys.size === 0) {
        ctx.selectedDocKeys.forEach(k => state.draftSelectedKeys.add(k));
    }
    const dlg = getOrCreateDialog();
    renderModalBody();
    if (!dlg.open) {
        dlg.showModal();
    }
    await Promise.allSettled([ensureTaxonomyLoaded(), loadKnownFolders()]);
    renderModalBody();
    if (activeTab === 'discover' && state.discoverMatches.length === 0) {
        await runDiscoverSearch();
    } else if (activeTab === 'sets') {
        await fetchWorkingSets();
    } else if (activeTab === 'acl') {
        await fetchAclData();
    }
}

export function initDocScopePicker() {
    if (initialized) return;
    initialized = true;
    injectStyles();

    PBWorkbench.subscribeAccount(() => {
        renderPill();
        hydrateScopeForContext({ force: true });
    });

    PBWorkbench.subscribeContext((ctx) => {
        renderPill();
        const account = PBWorkbench.getAccount();
        if (account) {
            const branch = ctx.branch && ctx.branch !== '%' ? ctx.branch : 'main';
            const nextKey = `${ctx.projectId || 'default'}::${branch}::${account.username || ctx.userId || 'default'}`;
            if (nextKey !== lastHydratedKey) {
                hydrateScopeForContext({ force: false });
            }
        }
    });

    if (typeof window !== 'undefined') {
        window.addEventListener('pb:docs-changed', () => {
            if (PBWorkbench.getAccount()) {
                hydrateScopeForContext({ force: true });
            }
        });
    }

    renderPill();
    if (PBWorkbench.getAccount()) {
        hydrateScopeForContext({ force: false });
    }
}

const PBDocScopePicker = {
    initDocScopePicker,
    openModal,
    clearScope,
    hydrateScopeForContext
};

if (typeof window !== 'undefined') {
    window.PBDocScopePicker = PBDocScopePicker;
}

export default PBDocScopePicker;
