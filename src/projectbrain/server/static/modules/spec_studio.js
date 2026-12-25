/**
 * ProjectBrain v3.1 — Expanded BA Spec Studio Copilot (`spec_studio.js`)
 *
 * Implements `/app/ba/spec-studio` (alias `/app/ba/specs`):
 * - Dynamic template catalog loaded from `GET /templates?project_id=...&active_only=true` supporting 8+ spec types
 *   (`brd`, `srs`, `prd`, `user_story`, `gherkin_ac`, `gap_analysis`, `api_contract`,
 *   `change_request`, `adr`, `test_plan`, plus `release_notes`, `status_report`, `roadmap`)
 * - AI Specification & Document generation via `POST /pm/generate-doc` with `save_as_doc=true`,
 *   `doc_key`, `folder_path`, `change_summary`, `doc_role`, `scope`, and `branch`
 * - Safe Markdown preview via `PBWorkbench.renderSafeMarkdown(...)` (DOMPurify + allowlist)
 *   plus raw Markdown copy & toggle
 * - Transparent `provider_used` & `fallback_reason` banner
 * - Lazy mount of `./feedback_widget.js` for inline `👍`/`👎` AI feedback & Attribution Badges
 * - Strict XSS safety: every dynamic API string uses `PBWorkbench.escapeHTML` or `renderSafeMarkdown`
 */

import { PBWorkbench } from './workbench_bridge.js';

const FALLBACK_TEMPLATES = [
    { template_key: 'brd', title: 'Business Requirements Document (BRD)', doc_role: 'brd', target_persona: 'ba', description: 'Business objectives, scope, stakeholder needs, and success KPIs.' },
    { template_key: 'srs', title: 'Software Requirements Specification (SRS)', doc_role: 'srs', target_persona: 'ba', description: 'Functional & non-functional system specs, interfaces, and constraints.' },
    { template_key: 'prd', title: 'Product Requirements Document (PRD)', doc_role: 'prd', target_persona: 'pm', description: 'Product goals, user personas, feature requirements, and release milestones.' },
    { template_key: 'user_story', title: 'User Stories & Acceptance Criteria', doc_role: 'spec', target_persona: 'ba', description: 'Agile user stories with INVEST criteria and acceptance checks.' },
    { template_key: 'gherkin_ac', title: 'Gherkin BDD Acceptance Criteria', doc_role: 'spec', target_persona: 'ba', description: 'Given/When/Then scenarios ready for requirement extraction & QA.' },
    { template_key: 'gap_analysis', title: 'Gap & Impact Analysis Report', doc_role: 'spec', target_persona: 'ba', description: 'Current-state vs target-state delta, risks, and migration steps.' },
    { template_key: 'api_contract', title: 'API Contract Specification', doc_role: 'api_contract', target_persona: 'tech_lead', description: 'Endpoints, request/response schemas, error codes, and auth rules.' },
    { template_key: 'change_request', title: 'Change Request (CR)', doc_role: 'spec', target_persona: 'ba', description: 'Scope change justification, impacted specs/code, and approval checklist.' },
    { template_key: 'adr', title: 'Architecture Decision Record (ADR)', doc_role: 'adr', target_persona: 'tech_lead', description: 'Context, considered alternatives, decision, and architectural consequences.' },
    { template_key: 'test_plan', title: 'Master Test & UAT Plan', doc_role: 'test_plan', target_persona: 'qc', description: 'Test strategy, scope, entry/exit criteria, and UAT sign-off matrix.' }
];

const esc = (v) => PBWorkbench.escapeHTML(v);

async function safeCopyText(text, containerEl = null) {
    if (typeof window.PBWorkbench?.copyText === 'function') {
        return window.PBWorkbench.copyText(text, containerEl);
    }
    const str = String(text ?? '');
    if (window.isSecureContext && navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
        try {
            await navigator.clipboard.writeText(str);
            return true;
        } catch (_) { /* fall through */ }
    }
    const host = (containerEl && containerEl.isConnected ? containerEl : null)
        || document.querySelector('dialog[open]')
        || document.body;
    if (!host) return false;
    const ta = document.createElement('textarea');
    ta.value = str;
    ta.setAttribute('readonly', '');
    ta.style.cssText = 'position:fixed;top:0;left:-9999px;opacity:0;';
    host.appendChild(ta);
    const prevFocus = document.activeElement;
    try {
        ta.focus({ preventScroll: true });
        ta.select();
        ta.setSelectionRange(0, str.length);
        return document.execCommand('copy');
    } catch (_) {
        return false;
    } finally {
        ta.remove();
        if (prevFocus && typeof prevFocus.focus === 'function' && prevFocus.isConnected) {
            try { prevFocus.focus({ preventScroll: true }); } catch (_) {}
        }
    }
}

let hostContainer = null;
let initialized = false;
let contextDirty = false;
let activeFetchSeq = 0;

const state = {
    projectId: 'default',
    sourceId: '',
    branch: 'main',
    templates: [...FALLBACK_TEMPLATES],
    sources: [],
    selectedTemplateKey: 'srs',
    form: {
        prompt: '',
        sourceId: '',
        includeSharedDocs: true,
        relationDepth: '1',
        saveAsDoc: true,
        docKey: '',
        title: '',
        docRole: 'srs',
        folderPath: '/specs',
        scope: 'project_shared',
        language: 'en',
        changeSummary: 'Initial draft generated via BA Spec Studio'
    },
    previewMode: 'rendered', // rendered | raw
    generating: false,
    exportingNative: false,
    templatesLoading: false,
    lastPrompt: '',
    lastResult: null,
    error: ''
};

function formatBadgeText(fmt) {
    const norm = String(fmt || 'markdown').trim().toLowerCase();
    if (norm === 'markdown' || norm === 'md') return 'MD';
    return norm.toUpperCase();
}

function extensionForTemplateFormat(fmt) {
    const norm = String(fmt || 'markdown').trim().toLowerCase();
    if (norm === 'docx') return '.docx';
    if (norm === 'xlsx') return '.xlsx';
    if (norm === 'csv') return '.csv';
    if (norm === 'txt') return '.txt';
    return '.md';
}

function parseDispositionFilename(headerVal, fallbackName) {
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

function effectiveBranch() {
    return state.branch === '%' ? 'main' : (state.branch || 'main');
}

function canPublishDoc() {
    const account = PBWorkbench.getAccount();
    if (!account || PBWorkbench.isPortalOnly()) return false;
    if (PBWorkbench.hasCapability('copilot:publish') || PBWorkbench.hasCapability('doc:write')) return true;
    return account.role === 'collaborator' || account.role === 'admin';
}

function normalizeApiTemplates(apiTemplates) {
    const fallbackByKey = new Map(FALLBACK_TEMPLATES.map(t => [t.template_key, t]));
    const byKey = new Map();
    (Array.isArray(apiTemplates) ? apiTemplates : []).forEach((t) => {
        const key = String(t?.template_key || '').trim().toLowerCase();
        if (!key) return;
        const existing = byKey.get(key);
        const isProjectScoped = Boolean(t.project_id && t.project_id !== '__global__');
        const existingIsProjectScoped = Boolean(existing?.project_id && existing.project_id !== '__global__');
        // Prefer project-scoped override over __global__ builtin for the same template_key
        if (existing && existingIsProjectScoped && !isProjectScoped) return;
        const fallback = fallbackByKey.get(key) || {};
        const rawFmt = String(t.format_type || fallback.format_type || 'markdown').trim().toLowerCase();
        const normFmt = (rawFmt === '' || rawFmt === 'md') ? 'markdown' : rawFmt;
        const parsedVer = Number(t.version ?? 1);
        byKey.set(key, {
            ...fallback,
            ...t,
            template_key: key,
            title: t.title || fallback.title || key.toUpperCase(),
            doc_role: t.doc_role || fallback.doc_role || 'spec',
            target_persona: t.target_persona || fallback.target_persona || 'ba',
            description: t.description || fallback.description || '',
            format_type: normFmt,
            is_default: Boolean(t.is_default),
            version: Number.isFinite(parsedVer) && parsedVer >= 1 ? parsedVer : 1,
            variables: Array.isArray(t.variables) ? t.variables : [],
            is_fallback_seed: false
        });
    });
    return Array.from(byKey.values());
}

function getSelectedTemplate() {
    return state.templates.find(t => t.template_key === state.selectedTemplateKey) || state.templates[0] || FALLBACK_TEMPLATES[0];
}

function syncFormFromDom() {
    if (!hostContainer) return;
    const val = (id) => hostContainer.querySelector(`#${id}`)?.value ?? '';
    const checked = (id, defVal) => {
        const el = hostContainer.querySelector(`#${id}`);
        return el ? Boolean(el.checked) : defVal;
    };
    state.form.prompt = val('ssPromptInput');
    state.form.sourceId = val('ssSourceSelect');
    state.form.includeSharedDocs = checked('ssIncludeShared', true);
    state.form.relationDepth = val('ssRelationDepth') || '1';
    state.form.saveAsDoc = checked('ssSaveAsDoc', state.form.saveAsDoc);
    state.form.docKey = val('ssDocKey').trim();
    state.form.title = val('ssDocTitle').trim();
    state.form.docRole = val('ssDocRole') || getSelectedTemplate()?.doc_role || 'spec';
    state.form.folderPath = val('ssFolderPath').trim() || '/specs';
    state.form.scope = val('ssDocScope') || 'project_shared';
    state.form.language = val('ssDocLanguage') || 'en';
    state.form.changeSummary = val('ssChangeSummary').trim();
}

function renderTemplateCardsHtml() {
    return `
        <div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(175px,1fr));gap:0.45rem;max-height:215px;overflow-y:auto;padding-right:0.25rem;">
            ${state.templates.map((tpl) => {
                const active = tpl.template_key === state.selectedTemplateKey;
                const fmtLabel = formatBadgeText(tpl.format_type);
                const verNum = Number(tpl.version || 1);
                return `
                    <button type="button"
                        class="dh-doc-item${active ? ' is-selected' : ''}"
                        data-ss-action="select-template"
                        data-template-key="${esc(tpl.template_key)}"
                        style="padding:0.48rem 0.6rem;">
                        <div style="display:flex;align-items:center;justify-content:space-between;gap:0.3rem;width:100%;">
                            <strong class="code-font" style="font-size:0.78rem;">${esc(tpl.template_key)}</strong>
                            <span class="dh-role-pill">${esc(tpl.doc_role || 'spec')}</span>
                        </div>
                        <div style="font-size:0.8rem;font-weight:600;margin-top:0.15rem;">${esc(tpl.title || tpl.template_key)}</div>
                        <div style="display:flex;align-items:center;gap:0.25rem;flex-wrap:wrap;margin-top:0.2rem;">
                            <span class="status-tag info dh-tag-xs">${esc(fmtLabel)}</span>
                            <span class="dh-ver-chip code-font" style="font-size:0.68rem;">v${esc(verNum)}</span>
                            ${tpl.is_default ? '<span class="status-tag success dh-tag-xs">Default</span>' : ''}
                        </div>
                        ${tpl.description ? `<div class="field-hint" style="font-size:0.71rem;line-height:1.3;">${esc(String(tpl.description).slice(0, 62))}${String(tpl.description).length > 62 ? '…' : ''}</div>` : ''}
                    </button>
                `;
            }).join('')}
        </div>
    `;
}

function renderResultPanelHtml() {
    const res = state.lastResult;
    if (state.generating) {
        return `
            <div class="card">
                <div class="loader"><i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> Synthesizing specification from codebase graph &amp; governed project knowledge...</div>
            </div>
        `;
    }
    if (state.error) {
        return `
            <div class="card">
                <div class="alert-banner alert-warning">
                    <div class="alert-banner-body">
                        <i class="fa-solid fa-triangle-exclamation" aria-hidden="true"></i>
                        <div>${esc(state.error)}</div>
                    </div>
                </div>
            </div>
        `;
    }
    if (!res) {
        return `
            <div class="card dh-empty-state">
                <div class="dh-empty-icon"><i class="fa-solid fa-compass-drafting" aria-hidden="true"></i></div>
                <h4>Ready to draft specification</h4>
                <p class="field-hint">Select a template above, describe the feature or change request, and generate a governed Markdown specification.</p>
            </div>
        `;
    }

    const docMarkdown = String(res.document || '');
    const providerUsed = res.provider_used || 'unknown';
    const providerLabel = res.provider_label || providerUsed;
    const modelUsed = res.model_used || '';
    const fallbackReason = String(res.fallback_reason || '').trim();
    const savedDoc = res.saved_document || res.saved_doc || null;
    const savedDocKey = savedDoc?.doc_key || res.doc_key || '';
    const savedVer = savedDoc?.version || res.doc_version || res.version || '';
    const savedStatus = savedDoc?.approval_status || savedDoc?.status || res.approval_status || '';
    const sourceMemories = Array.isArray(res.source_memories) ? res.source_memories : [];
    const graphMatches = Array.isArray(res.graph_matches) ? res.graph_matches : [];
    const appliedRules = Array.isArray(res.applied_learned_rules) ? res.applied_learned_rules : [];
    const activeTpl = getSelectedTemplate();
    const exportTemplateId = res.template_applied?.id || activeTpl?.id || '';
    const exportFormatType = res.template_applied?.format_type || activeTpl?.format_type || 'markdown';

    return `
        <div class="card" style="display:flex;flex-direction:column;gap:0.85rem;">
            <div class="card-title-row">
                <div style="display:flex;align-items:center;gap:0.5rem;flex-wrap:wrap;">
                    <h3><i class="fa-solid fa-file-lines" aria-hidden="true"></i> Generated Specification</h3>
                    <span class="status-tag info">Provider: ${esc(providerLabel)}</span>
                    ${modelUsed && modelUsed !== 'none' ? `<span class="status-tag muted">Model: ${esc(modelUsed)}</span>` : ''}
                </div>
                <div style="display:flex;gap:0.45rem;flex-wrap:wrap;">
                    <div class="dh-segmented" role="group" aria-label="Preview format">
                        <button type="button" class="btn btn-sm ${state.previewMode === 'rendered' ? 'btn-primary' : 'btn-secondary'}" data-ss-action="preview-mode" data-mode="rendered">Preview</button>
                        <button type="button" class="btn btn-sm ${state.previewMode === 'raw' ? 'btn-primary' : 'btn-secondary'}" data-ss-action="preview-mode" data-mode="raw">Raw MD</button>
                    </div>
                    <button type="button" class="btn btn-secondary btn-sm" data-ss-action="copy-md">
                        <i class="fa-regular fa-copy" aria-hidden="true"></i> Copy Markdown
                    </button>
                    ${exportTemplateId ? `
                        <button type="button" class="btn btn-secondary btn-sm" data-ss-action="export-native-template" data-template-id="${esc(exportTemplateId)}" data-format-type="${esc(exportFormatType)}" ${state.exportingNative ? 'disabled' : ''}>
                            <i class="fa-solid ${state.exportingNative ? 'fa-spinner fa-spin' : 'fa-file-export'}" aria-hidden="true"></i>
                            ${esc(state.exportingNative ? 'Exporting...' : `Export Native Format (${formatBadgeText(exportFormatType)})`)}
                        </button>
                    ` : ''}
                </div>
            </div>

            ${fallbackReason ? `
                <div class="ai-fallback-banner" role="status">
                    <i class="fa-solid fa-circle-info" aria-hidden="true"></i>
                    <span>Fell back cleanly: ${esc(fallbackReason)}</span>
                </div>
            ` : ''}

            ${savedDocKey ? `
                <div class="alert-banner" style="background:var(--success-tint);border-left:3px solid var(--success);">
                    <div class="alert-banner-body">
                        <i class="fa-solid fa-circle-check" style="color:var(--success);" aria-hidden="true"></i>
                        <div>
                            Saved to Document Hub as <code class="code-font">${esc(savedDocKey)}</code>
                            ${savedVer ? `(<code class="code-font">${esc(savedVer)}</code>)` : ''}
                            ${savedStatus ? `· Status: <strong>${esc(savedStatus)}</strong>` : ''}
                        </div>
                    </div>
                    <button type="button" class="btn btn-secondary btn-sm" data-ss-action="open-in-dochub" data-doc-key="${esc(savedDocKey)}" data-doc-version="${esc(savedVer)}">
                        <i class="fa-solid fa-folder-open" aria-hidden="true"></i> Open in Document Hub
                    </button>
                </div>
            ` : ''}

            <div id="ssFeedbackWidgetSlot">
                ${appliedRules.length > 0 ? `
                    <div style="display:flex;align-items:center;gap:0.4rem;flex-wrap:wrap;font-size:0.78rem;">
                        <span class="field-hint">Applied Learned Rules:</span>
                        ${appliedRules.map(r => `<span class="status-tag info dh-tag-xs">${esc(r.rule_code || r.id || '')} · ${esc(r.contributed_by || '')}</span>`).join('')}
                    </div>
                ` : ''}
            </div>

            ${state.previewMode === 'raw'
                ? `<pre style="max-height:540px;overflow:auto;padding:0.9rem;background:var(--code-bg);color:var(--code-text);border:1px solid var(--code-border);border-radius:var(--radius-sm);font-size:0.82rem;white-space:pre-wrap;"><code>${esc(docMarkdown)}</code></pre>`
                : `<div class="dh-markdown-body" style="padding:0.85rem;border:1px solid var(--border-subtle);border-radius:var(--radius-md);background:var(--bg-canvas);max-height:600px;overflow:auto;">${PBWorkbench.renderSafeMarkdown(docMarkdown)}</div>`
            }

            ${(sourceMemories.length > 0 || graphMatches.length > 0) ? `
                <details style="border-top:1px solid var(--border-subtle);padding-top:0.65rem;">
                    <summary style="cursor:pointer;font-weight:600;font-size:0.84rem;">
                        Grounding Context (${esc(sourceMemories.length)} memories · ${esc(graphMatches.length)} graph symbols)
                    </summary>
                    <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:0.6rem;margin-top:0.6rem;">
                        ${sourceMemories.slice(0, 6).map(m => `
                            <div style="padding:0.55rem;border:1px solid var(--border-subtle);border-radius:var(--radius-sm);background:var(--bg-elevated);font-size:0.78rem;">
                                <div style="font-weight:600;color:var(--brand);text-transform:uppercase;font-size:0.7rem;">${esc(m.primary_sector || 'memory')}</div>
                                <div>${esc(String(m.content || '').slice(0, 140))}${String(m.content || '').length > 140 ? '…' : ''}</div>
                            </div>
                        `).join('')}
                        ${graphMatches.slice(0, 6).map(g => `
                            <div style="padding:0.55rem;border:1px solid var(--border-subtle);border-radius:var(--radius-sm);background:var(--bg-elevated);font-size:0.78rem;">
                                <div style="font-weight:600;color:var(--info);font-size:0.7rem;">${esc(g.type || g.kind || 'graph_node')}</div>
                                <div class="code-font">${esc(g.label || g.name || g.id || '')}</div>
                                ${g.source_id ? `<span class="dh-source-pill">${esc(g.source_id)}</span>` : ''}
                            </div>
                        `).join('')}
                    </div>
                </details>
            ` : ''}
        </div>
    `;
}

function renderMainView() {
    if (!hostContainer) return;
    if (PBWorkbench.isPortalOnly()) {
        hostContainer.innerHTML = `
            <div class="card dh-empty-state">
                <div class="dh-empty-icon"><i class="fa-solid fa-lock" aria-hidden="true"></i></div>
                <h3>Restricted Copilot</h3>
                <p class="field-hint">BA Spec Studio is restricted to internal project collaborators.</p>
            </div>
        `;
        return;
    }

    const activeTpl = getSelectedTemplate();
    const canPublish = canPublishDoc();
    const sourceOptions = [
        `<option value=""${!state.form.sourceId ? ' selected' : ''}>All Sources (Project-Wide)</option>`,
        `<option value="__shared__"${state.form.sourceId === '__shared__' ? ' selected' : ''}>__shared__</option>`,
        `<option value="__default__"${state.form.sourceId === '__default__' ? ' selected' : ''}>__default__</option>`,
        ...(state.sources || []).map(s => {
            const sid = s.source_id || '';
            if (!sid) return '';
            return `<option value="${esc(sid)}"${state.form.sourceId === sid ? ' selected' : ''}>${esc(s.display_name ? `${sid} (${s.display_name})` : sid)}</option>`;
        })
    ].join('');

    const variablesList = Array.isArray(activeTpl?.variables) ? activeTpl.variables : [];

    hostContainer.innerHTML = `
        <div class="view-header dh-view-header">
            <div>
                <h2>BA Spec Studio Copilot</h2>
                <p class="description-text">
                    Template-driven AI authoring &amp; versioned publishing for <code class="code-font">${esc(state.projectId)}</code>
                    · Branch <code class="code-font">${esc(effectiveBranch())}</code>
                </p>
            </div>
            <div class="dh-header-actions">
                <button type="button" class="btn btn-secondary btn-sm" data-ss-action="goto-workspace">
                    <i class="fa-solid fa-list-check" aria-hidden="true"></i> BA Workspace
                </button>
                <button type="button" class="btn btn-secondary btn-sm" data-ss-action="refresh-templates">
                    <i class="fa-solid fa-rotate" aria-hidden="true"></i> Reload Templates
                </button>
            </div>
        </div>

        <div class="card" style="margin-bottom:1rem;">
            <div class="card-title-row" style="margin-bottom:0.6rem;">
                <div>
                    <h4><i class="fa-solid fa-layer-group" aria-hidden="true"></i> Specification Templates (${esc(state.templates.length)})</h4>
                    <p class="field-hint">Loaded dynamically from <code class="code-font">/templates</code>. Pick a template to configure document role and structure.</p>
                </div>
                ${activeTpl?.markdown_template ? `
                    <button type="button" class="btn btn-secondary btn-sm" data-ss-action="scaffold-prompt">
                        <i class="fa-solid fa-wand-sparkles" aria-hidden="true"></i> Scaffold Prompt from Template
                    </button>
                ` : ''}
            </div>
            ${renderTemplateCardsHtml()}
            ${variablesList.length > 0 ? `
                <div style="margin-top:0.6rem;display:flex;align-items:center;gap:0.35rem;flex-wrap:wrap;font-size:0.78rem;">
                    <span class="field-hint">Template variables:</span>
                    ${variablesList.map(v => `<span class="dh-ver-chip code-font">{{${esc(v)}}}</span>`).join('')}
                </div>
            ` : ''}
        </div>

        <form id="ssGenerateForm" class="card stack-form" style="margin-bottom:1rem;">
            <div class="form-group">
                <label for="ssPromptInput">Specification Prompt &amp; Business Context</label>
                <textarea id="ssPromptInput" rows="4" required placeholder="Describe the feature, business rules, API endpoints, edge cases, and acceptance criteria to synthesize...">${esc(state.form.prompt)}</textarea>
            </div>

            <div class="ai-settings-row">
                <div class="form-group">
                    <label for="ssSourceSelect">Target Source Scope</label>
                    <select id="ssSourceSelect">${sourceOptions}</select>
                </div>
                <div class="form-group">
                    <label for="ssRelationDepth">Cross-Source Relation Depth</label>
                    <select id="ssRelationDepth">
                        <option value="0"${state.form.relationDepth === '0' ? ' selected' : ''}>0 (Current source only)</option>
                        <option value="1"${state.form.relationDepth === '1' ? ' selected' : ''}>1 (Direct dependencies)</option>
                        <option value="2"${state.form.relationDepth === '2' ? ' selected' : ''}>2 (Extended graph)</option>
                    </select>
                </div>
            </div>

            <label class="checkbox-row" for="ssIncludeShared">
                <input type="checkbox" id="ssIncludeShared" ${state.form.includeSharedDocs ? 'checked' : ''}>
                <span>Include <code class="code-font">__shared__</code> specifications, ADRs, and OpenAPI contracts</span>
            </label>

            ${canPublish ? `
                <div style="border-top:1px solid var(--border-subtle);padding-top:0.75rem;display:flex;flex-direction:column;gap:0.65rem;">
                    <label class="checkbox-row" for="ssSaveAsDoc">
                        <input type="checkbox" id="ssSaveAsDoc" ${state.form.saveAsDoc ? 'checked' : ''}>
                        <span><strong>Save as Versioned Document</strong> (<code class="code-font">save_as_doc=true</code> — respects project approval governance)</span>
                    </label>

                    <div id="ssSaveFieldsWrap" ${state.form.saveAsDoc ? '' : 'hidden'}>
                        <div class="ai-settings-row">
                            <div class="form-group">
                                <label for="ssDocKey">Document Key (doc_key)</label>
                                <input type="text" id="ssDocKey" value="${esc(state.form.docKey)}" placeholder="e.g. checkout-v2-srs" pattern="[a-z0-9][a-z0-9_-]{0,127}">
                            </div>
                            <div class="form-group">
                                <label for="ssDocTitle">Document Title</label>
                                <input type="text" id="ssDocTitle" value="${esc(state.form.title)}" placeholder="e.g. Checkout v2 Software Requirements Spec">
                            </div>
                        </div>
                        <div class="ai-settings-row" style="margin-top:0.5rem;">
                            <div class="form-group">
                                <label for="ssFolderPath">Folder Path</label>
                                <input type="text" id="ssFolderPath" value="${esc(state.form.folderPath)}" placeholder="/specs">
                            </div>
                            <div class="form-group">
                                <label for="ssDocRole">Document Role</label>
                                <input type="text" id="ssDocRole" value="${esc(state.form.docRole)}" placeholder="srs">
                            </div>
                        </div>
                        <div class="ai-settings-row" style="margin-top:0.5rem;">
                            <div class="form-group">
                                <label for="ssDocScope">Scope</label>
                                <select id="ssDocScope">
                                    <option value="project_shared"${state.form.scope === 'project_shared' ? ' selected' : ''}>project_shared</option>
                                    <option value="source"${state.form.scope === 'source' ? ' selected' : ''}>source</option>
                                </select>
                            </div>
                            <div class="form-group">
                                <label for="ssDocLanguage">Language</label>
                                <select id="ssDocLanguage">
                                    <option value="en"${state.form.language === 'en' ? ' selected' : ''}>English (en)</option>
                                    <option value="vi"${state.form.language === 'vi' ? ' selected' : ''}>Vietnamese (vi)</option>
                                    <option value="ja"${state.form.language === 'ja' ? ' selected' : ''}>Japanese (ja)</option>
                                </select>
                            </div>
                        </div>
                        <div class="form-group" style="margin-top:0.5rem;">
                            <label for="ssChangeSummary">Change Summary</label>
                            <input type="text" id="ssChangeSummary" value="${esc(state.form.changeSummary)}" placeholder="Describe this specification draft">
                        </div>
                    </div>
                </div>
            ` : ''}

            <div class="form-actions-end">
                <button type="submit" class="btn btn-primary" ${state.generating ? 'disabled' : ''}>
                    <i class="fa-solid ${state.generating ? 'fa-spinner fa-spin' : 'fa-wand-magic-sparkles'}" aria-hidden="true"></i>
                    ${state.generating ? 'Generating Specification...' : `Generate ${esc(activeTpl?.template_key?.toUpperCase() || 'Spec')}`}
                </button>
            </div>
        </form>

        ${renderResultPanelHtml()}
    `;

    if (state.lastResult && !state.generating) {
        mountFeedbackWidgetIfAvailable();
    }
}

async function mountFeedbackWidgetIfAvailable() {
    const slot = hostContainer?.querySelector('#ssFeedbackWidgetSlot');
    const res = state.lastResult;
    if (!slot || !res) return;

    try {
        const mod = await import('./feedback_widget.js');
        const mountFn = mod?.mountFeedbackWidget || mod?.renderFeedbackWidget || mod?.default?.mount || mod?.default;
        if (typeof mountFn === 'function') {
            const savedDoc = res.saved_document || res.saved_doc || null;
            await mountFn(slot, {
                projectId: state.projectId || 'default',
                sourceId: state.form.sourceId || state.sourceId || '__default__',
                branch: effectiveBranch(),
                sourceSurface: 'spec_studio',
                queryText: state.lastPrompt,
                aiAnswer: res.document || '',
                aiOriginalAnswer: res.document || '',
                providerUsed: res.provider_used || '',
                modelUsed: res.model_used || '',
                appliedLearnedRules: Array.isArray(res.applied_learned_rules) ? res.applied_learned_rules : [],
                sourceMemoryIds: (Array.isArray(res.source_memories) ? res.source_memories : []).map(m => m?.id).filter(Boolean),
                docKey: savedDoc?.doc_key || state.form.docKey || '',
                docVersion: savedDoc?.version || res.doc_version || ''
            });
        }
    } catch (_) {
        // Optional Wave 2 module (`feedback_widget.js`) — ignore cleanly if not yet loaded
    }
}

// =========================================================================
// Data Loading & Generation
// =========================================================================

async function loadTemplatesAndSources() {
    if (PBWorkbench.isPortalOnly()) return;
    const seq = ++activeFetchSeq;
    state.templatesLoading = true;

    const proj = encodeURIComponent(state.projectId || 'default');
    const br = encodeURIComponent(effectiveBranch());

    const [tplRes, srcRes] = await Promise.allSettled([
        PBWorkbench.apiJson(`/templates?project_id=${proj}&active_only=true`),
        PBWorkbench.apiJson(`/master/sources?project_id=${proj}&branch=${br}`)
    ]);

    if (seq !== activeFetchSeq) return;

    if (tplRes.status === 'fulfilled') {
        const payload = tplRes.value;
        const rawTpls = Array.isArray(payload?.templates)
            ? payload.templates
            : (Array.isArray(payload?.items) ? payload.items : (Array.isArray(payload) ? payload : []));
        const normalized = normalizeApiTemplates(rawTpls);
        state.templates = normalized.length > 0 ? normalized : [...FALLBACK_TEMPLATES];
    } else {
        state.templates = [...FALLBACK_TEMPLATES];
    }

    if (srcRes.status === 'fulfilled') {
        state.sources = Array.isArray(srcRes.value?.sources) ? srcRes.value.sources : [];
    }

    if (!state.templates.some(t => t.template_key === state.selectedTemplateKey)) {
        state.selectedTemplateKey = state.templates[0]?.template_key || 'srs';
    }
    state.templatesLoading = false;
    renderMainView();
}

async function generateSpecification() {
    syncFormFromDom();
    const prompt = state.form.prompt.trim();
    if (!prompt) {
        PBWorkbench.showToast('Please enter a specification prompt.', 'warning');
        return;
    }

    const activeTpl = getSelectedTemplate();
    const saveAsDoc = canPublishDoc() && state.form.saveAsDoc;
    if (saveAsDoc && state.form.docKey && !/^[a-z0-9][a-z0-9_-]{0,127}$/.test(state.form.docKey)) {
        PBWorkbench.showToast('doc_key must match [a-z0-9][a-z0-9_-]{0,127}.', 'warning');
        return;
    }

    state.generating = true;
    state.error = '';
    state.lastPrompt = prompt;
    renderMainView();

    const account = PBWorkbench.getAccount();
    const payload = {
        prompt,
        doc_type: activeTpl.template_key,
        template_key: activeTpl.template_key,
        project_id: state.projectId || 'default',
        user_id: state.projectId || 'default',
        branch: effectiveBranch(),
        author: account?.username || 'ba',
        include_shared_docs: Boolean(state.form.includeSharedDocs),
        relation_depth: Number(state.form.relationDepth || 1),
        save_as_doc: saveAsDoc
    };
    if (activeTpl?.id) payload.template_id = activeTpl.id;
    if (state.form.sourceId) payload.source_id = state.form.sourceId;
    if (saveAsDoc) {
        if (state.form.docKey) payload.doc_key = state.form.docKey;
        if (state.form.title) payload.title = state.form.title;
        if (state.form.docRole) payload.doc_role = state.form.docRole;
        if (state.form.folderPath) payload.folder_path = state.form.folderPath;
        if (state.form.changeSummary) payload.change_summary = state.form.changeSummary;
        if (state.form.scope) payload.scope = state.form.scope;
        if (state.form.language) payload.language = state.form.language;
    }

    try {
        state.lastResult = await PBWorkbench.apiJson('/pm/generate-doc', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        });
        PBWorkbench.showToast('Specification generated.', 'success');
    } catch (err) {
        state.error = err?.message || 'Failed to generate specification.';
        PBWorkbench.showToast(state.error, 'error');
    } finally {
        state.generating = false;
        renderMainView();
    }
}

async function exportNativeTemplateFormat(explicitTemplateId = '', explicitFormatType = '') {
    const activeTpl = getSelectedTemplate();
    const tplId = explicitTemplateId || state.lastResult?.template_applied?.id || activeTpl?.id || '';
    if (!tplId) {
        PBWorkbench.showToast('Select a saved template with an ID to export in native format.', 'warning');
        return;
    }

    const docMarkdown = String(state.lastResult?.document || '');
    if (!docMarkdown.trim()) {
        PBWorkbench.showToast('Generate a specification first before exporting.', 'warning');
        return;
    }

    const savedDoc = state.lastResult?.saved_document || state.lastResult?.saved_doc || null;
    const exportTitle = (
        state.form.title ||
        savedDoc?.title ||
        state.lastResult?.title ||
        activeTpl?.title ||
        activeTpl?.template_key ||
        'specification'
    );
    const fmt = explicitFormatType || state.lastResult?.template_applied?.format_type || activeTpl?.format_type || 'markdown';

    state.exportingNative = true;
    renderMainView();

    try {
        const res = await PBWorkbench.apiFetch(`/templates/${encodeURIComponent(tplId)}/render-export`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                project_id: state.projectId || 'default',
                title: exportTitle,
                markdown_content: docMarkdown,
                output_format: 'native'
            })
        });
        if (!res.ok) {
            let errMsg = `Export failed (HTTP ${res.status})`;
            try {
                const errData = await res.clone().json();
                if (errData?.detail && typeof errData.detail === 'object') {
                    errMsg = String(errData.detail.message || errData.detail.error || errMsg);
                } else if (errData?.detail) {
                    errMsg = String(errData.detail);
                } else if (errData?.message) {
                    errMsg = String(errData.message);
                }
            } catch (_) {
                // Non-JSON error body
            }
            throw new Error(errMsg);
        }

        const slug = String(exportTitle || activeTpl?.template_key || 'specification')
            .toLowerCase()
            .replace(/[^a-z0-9_-]+/g, '_')
            .replace(/^[_-]+|[_-]+$/g, '')
            .slice(0, 64) || 'specification';
        const fallbackName = `${slug}${extensionForTemplateFormat(fmt)}`;
        const filename = parseDispositionFilename(res.headers?.get?.('Content-Disposition') || '', fallbackName);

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
            try { URL.revokeObjectURL(objUrl); } catch (_) {}
        }, 2000);

        PBWorkbench.showToast(`Exported ${filename}.`, 'success', 2800);
    } catch (err) {
        PBWorkbench.showToast(err?.message || 'Native template export failed.', 'error');
    } finally {
        state.exportingNative = false;
        renderMainView();
    }
}

// =========================================================================
// Event Binding & Lifecycle
// =========================================================================

function bindContainerEvents(container) {
    container.addEventListener('click', async (e) => {
        const btn = e.target.closest('[data-ss-action]');
        if (!btn) return;
        const action = btn.getAttribute('data-ss-action');

        if (action === 'select-template') {
            syncFormFromDom();
            const key = btn.getAttribute('data-template-key');
            if (key) {
                state.selectedTemplateKey = key;
                const tpl = getSelectedTemplate();
                if (tpl?.doc_role) state.form.docRole = tpl.doc_role;
                renderMainView();
            }
        } else if (action === 'scaffold-prompt') {
            syncFormFromDom();
            const tpl = getSelectedTemplate();
            if (tpl?.markdown_template) {
                const header = `Draft a ${tpl.title || tpl.template_key} following this structure:\n\n`;
                state.form.prompt = state.form.prompt.trim()
                    ? `${state.form.prompt.trim()}\n\n${header}${tpl.markdown_template}`
                    : `${header}${tpl.markdown_template}`;
                renderMainView();
            }
        } else if (action === 'refresh-templates') {
            syncFormFromDom();
            await loadTemplatesAndSources();
        } else if (action === 'goto-workspace') {
            PBWorkbench.navigateTo('/app/ba/workspace');
        } else if (action === 'preview-mode') {
            state.previewMode = btn.getAttribute('data-mode') || 'rendered';
            renderMainView();
        } else if (action === 'copy-md') {
            const md = state.lastResult?.document || '';
            const ok = await safeCopyText(md, btn.closest('dialog') || null);
            if (ok) {
                PBWorkbench.showToast('Markdown copied to clipboard.', 'success', 2400);
            } else {
                PBWorkbench.showToast('Clipboard copy failed.', 'error');
            }
        } else if (action === 'export-native-template') {
            await exportNativeTemplateFormat(
                btn.getAttribute('data-template-id') || '',
                btn.getAttribute('data-format-type') || 'markdown'
            );
        } else if (action === 'open-in-dochub') {
            const dk = btn.getAttribute('data-doc-key');
            const ver = btn.getAttribute('data-doc-version');
            const p = new URLSearchParams();
            if (dk) p.set('doc_key', dk);
            if (ver) p.set('version', ver);
            PBWorkbench.navigateTo(`/app/docs?${p.toString()}`);
        }
    });

    container.addEventListener('change', (e) => {
        if (e.target.id === 'ssSaveAsDoc') {
            state.form.saveAsDoc = Boolean(e.target.checked);
            const wrap = container.querySelector('#ssSaveFieldsWrap');
            if (wrap) wrap.hidden = !state.form.saveAsDoc;
        }
    });

    container.addEventListener('submit', async (e) => {
        if (e.target.id === 'ssGenerateForm') {
            e.preventDefault();
            await generateSpecification();
        }
    });
}

async function onActivate(payload = {}) {
    if (payload.container && !hostContainer) {
        hostContainer = payload.container;
        bindContainerEvents(hostContainer);
    } else if (!hostContainer) {
        hostContainer = document.getElementById('baSpecStudioTab');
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
    if (ctxChanged && !state.form.sourceId && nextSrc) {
        state.form.sourceId = nextSrc;
    }

    if (ctxChanged || contextDirty || state.sources.length === 0) {
        contextDirty = false;
        await loadTemplatesAndSources();
    } else {
        renderMainView();
    }
}

export async function init({ container } = {}) {
    if (!initialized) {
        initialized = true;
        hostContainer = container || document.getElementById('baSpecStudioTab');
        if (hostContainer) {
            bindContainerEvents(hostContainer);
        }
    }
}

PBWorkbench.registerTabHooks('baSpecStudioTab', onActivate);

PBWorkbench.subscribeContext((nextCtx) => {
    const tabEl = hostContainer || document.getElementById('baSpecStudioTab');
    const nextProj = nextCtx?.projectId || 'default';
    const nextSrc = nextCtx?.sourceId || '';
    const nextBr = nextCtx?.branch || 'main';

    if (nextProj === state.projectId && nextSrc === state.sourceId && nextBr === state.branch) {
        return;
    }

    state.projectId = nextProj;
    state.sourceId = nextSrc;
    state.branch = nextBr;
    state.form.sourceId = nextSrc;

    if (tabEl && tabEl.classList.contains('active')) {
        loadTemplatesAndSources();
    } else {
        contextDirty = true;
    }
});

PBWorkbench.subscribeAccount(() => {
    const tabEl = hostContainer || document.getElementById('baSpecStudioTab');
    if (tabEl && tabEl.classList.contains('active')) {
        renderMainView();
    }
});

export default {
    init,
    onActivate
};
