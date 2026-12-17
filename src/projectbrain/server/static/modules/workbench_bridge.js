/**
 * ProjectBrain v3.1 SPA ES Module Bridge (`PBWorkbench`)
 * Shared interface between core `app.js` and modular Wave 1/2/3 feature views:
 * doc_hub.js, ba_workspace.js, ba_rtm.js, spec_studio.js, qc_workbench.js,
 * qc_uat.js, qc_rca.js, learning_hub.js, feedback_widget.js, pm_release_hub.js,
 * client_portal.js, and persona_nav.js.
 */

import DOMPurify, { isSafeUrl } from '../vendor/dompurify.min.js';

const SAFE_TEXT_NODE_TAGS = new Set([
    'div', 'span', 'p', 'strong', 'em', 'code', 'pre',
    'small', 'h3', 'h4', 'h5', 'ul', 'ol', 'li', 'dt', 'dd', 'mark'
]);

const DEFAULT_CLIENT_CAPABILITIES = [
    'portal:only',
    'doc:read_approved',
    'doc:comment',
    'learning:submit_feedback',
    'uat:client_signoff',
    'export:download'
];

const contextListeners = new Set();
const accountListeners = new Set();
const pendingRouteDefs = [];
const pendingTabHooks = [];

const docScopeState = {
    workingSetId: null,
    workingSetName: '',
    selectedDocKeys: [],
    authorizedDocsCount: 0,
    totalProjectDocs: 0,
    revokedCount: 0
};

let runtimeBindings = {
    fetchImpl: null,
    getContext: null,
    getAccount: null,
    refreshAccount: null,
    showToast: null,
    confirmAction: null,
    escapeHTML: null,
    registerRoutes: null,
    registerTabHooks: null,
    navigateTo: null,
    onUnauthorized: null
};

function defaultEscapeHTML(val) {
    if (val === null || val === undefined) return '';
    return String(val).replace(/[&<>'"]/g, tag => ({
        '&': '&amp;',
        '<': '&lt;',
        '>': '&gt;',
        "'": '&#39;',
        '"': '&quot;'
    }[tag] || tag));
}

function normalizeStringArray(raw) {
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

function normalizeAccount(rawAccount) {
    if (!rawAccount || typeof rawAccount !== 'object') return null;
    const role = String(rawAccount.role || 'reader').trim().toLowerCase();
    let capabilities = normalizeStringArray(
        rawAccount.capabilities ?? rawAccount.effective_capabilities ?? rawAccount.capabilities_json
    );
    let allowedPersonas = normalizeStringArray(
        rawAccount.allowed_personas ?? rawAccount.allowed_personas_json
    );
    let primaryPersona = String(
        rawAccount.active_persona || rawAccount.primary_persona || ''
    ).trim().toLowerCase();

    // Q4 fallback mapping when running against pre-persona payloads
    if (!primaryPersona) {
        if (role === 'reader') {
            primaryPersona = 'client';
        } else {
            primaryPersona = 'developer';
        }
    }

    if (allowedPersonas.length === 0) {
        if (role === 'admin') {
            allowedPersonas = ['developer', 'pm', 'ba', 'qc', 'tech_lead', 'client'];
        } else if (role === 'reader' && primaryPersona === 'client') {
            allowedPersonas = ['client'];
        } else {
            allowedPersonas = [primaryPersona];
        }
    }

    if (capabilities.length === 0) {
        if (role === 'admin') {
            capabilities = ['*'];
        } else if (role === 'reader' && primaryPersona === 'client') {
            capabilities = [...DEFAULT_CLIENT_CAPABILITIES];
        }
    }

    return {
        ...rawAccount,
        username: String(rawAccount.username || ''),
        display_name: String(rawAccount.display_name || rawAccount.username || ''),
        role,
        primary_persona: String(rawAccount.primary_persona || primaryPersona).trim().toLowerCase(),
        active_persona: primaryPersona,
        allowed_personas: allowedPersonas,
        capabilities
    };
}

function stripTokenQueryParam(url) {
    if (typeof url !== 'string') return url;
    if (!url.includes('token=')) return url;
    try {
        const origin = typeof window !== 'undefined' ? window.location.origin : 'http://localhost';
        const parsed = new URL(url, origin);
        if (parsed.searchParams.has('token')) {
            parsed.searchParams.delete('token');
            const isRelative = !/^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(url);
            if (isRelative) {
                const qs = parsed.searchParams.toString();
                return parsed.pathname + (qs ? `?${qs}` : '') + parsed.hash;
            }
            return parsed.toString();
        }
    } catch (_) {
        // Return original if non-standard URL string
    }
    return url;
}

/**
 * Render inline Markdown constructs safely (code spans, bold, italic, strike, links).
 * External/tracking images ![alt](url) are intentionally neutralized to plain text badges.
 */
function renderInlineMarkdown(rawText) {
    const codeSlots = [];
    let text = String(rawText ?? '');

    // Preserve inline code spans first so inner markdown characters are not transformed
    text = text.replace(/`([^`\n]+)`/g, (_, codeContent) => {
        const idx = codeSlots.length;
        codeSlots.push(`<code>${defaultEscapeHTML(codeContent)}</code>`);
        return `\u0000CODE${idx}\u0000`;
    });

    // Escape raw HTML before applying Markdown syntax
    text = defaultEscapeHTML(text);

    // Block external/tracking images: ![alt](url) -> safe muted text indicator (zero <img> tags)
    text = text.replace(/!\[([^\]]*)\]\(([^)]+)\)/g, (_, alt) => {
        const label = alt && alt.trim() ? alt.trim() : 'image omitted';
        return `<span class="md-image-blocked">[Image: ${label}]</span>`;
    });

    // Links: [label](url) -> allow only safe URLs
    text = text.replace(/\[([^\]]+)\]\(([^)\s]+)(?:\s+&quot;([^&]*)&quot;)?\)/g, (_, label, rawHref, title) => {
        const unescapedHref = rawHref.replace(/&amp;/g, '&');
        if (!isSafeUrl(unescapedHref)) {
            return `<span class="md-unsafe-link">${label}</span>`;
        }
        const safeHref = defaultEscapeHTML(unescapedHref);
        const titleAttr = title ? ` title="${title}"` : '';
        return `<a href="${safeHref}"${titleAttr}>${label}</a>`;
    });

    // Bold, italic, strikethrough
    text = text.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
    text = text.replace(/__([^_]+)__/g, '<strong>$1</strong>');
    text = text.replace(/~~([^~]+)~~/g, '<del>$1</del>');
    text = text.replace(/(^|[^*])\*([^*\n]+)\*(?!\*)/g, '$1<em>$2</em>');
    text = text.replace(/(^|[^_])_([^_\n]+)_(?!_)/g, '$1<em>$2</em>');

    // Restore inline code spans
    text = text.replace(/\u0000CODE(\d+)\u0000/g, (_, idx) => codeSlots[Number(idx)] || '');
    return text;
}

function isTableSeparatorLine(line) {
    return /^\s*\|?(\s*:?-{3,}:?\s*\|)+\s*:?-{3,}:?\s*\|?\s*$/.test(line);
}

function splitTableCells(line) {
    let trimmed = line.trim();
    if (trimmed.startsWith('|')) trimmed = trimmed.slice(1);
    if (trimmed.endsWith('|')) trimmed = trimmed.slice(0, -1);
    return trimmed.split('|').map(cell => cell.trim());
}

/**
 * Convert Markdown to sanitized HTML via allowlisted Markdown parser + vendored DOMPurify.
 */
function renderSafeMarkdown(mdText) {
    if (mdText === null || mdText === undefined) return '';
    const src = String(mdText).replace(/\r\n?/g, '\n');
    if (!src.trim()) return '';

    const lines = src.split('\n');
    const out = [];
    let i = 0;

    while (i < lines.length) {
        const line = lines[i];

        // Blank line
        if (!line.trim()) {
            i += 1;
            continue;
        }

        // Fenced code block ```lang
        const fenceMatch = line.match(/^```([a-zA-Z0-9_-]*)\s*$/);
        if (fenceMatch) {
            const lang = fenceMatch[1] ? `language-${fenceMatch[1].toLowerCase()}` : '';
            const codeLines = [];
            i += 1;
            while (i < lines.length && !/^```\s*$/.test(lines[i])) {
                codeLines.push(lines[i]);
                i += 1;
            }
            if (i < lines.length) i += 1; // skip closing fence
            const classAttr = lang ? ` class="${defaultEscapeHTML(lang)}"` : '';
            out.push(`<pre><code${classAttr}>${defaultEscapeHTML(codeLines.join('\n'))}</code></pre>`);
            continue;
        }

        // Headings # .. ######
        const headingMatch = line.match(/^(#{1,6})\s+(.*)$/);
        if (headingMatch) {
            const level = headingMatch[1].length;
            out.push(`<h${level}>${renderInlineMarkdown(headingMatch[2].trim())}</h${level}>`);
            i += 1;
            continue;
        }

        // Horizontal rule
        if (/^\s*(?:---+|\*\*\*+|___+)\s*$/.test(line)) {
            out.push('<hr>');
            i += 1;
            continue;
        }

        // Blockquote
        if (/^\s*>\s?/.test(line)) {
            const quoteLines = [];
            while (i < lines.length && /^\s*>\s?/.test(lines[i])) {
                quoteLines.push(lines[i].replace(/^\s*>\s?/, ''));
                i += 1;
            }
            out.push(`<blockquote><p>${quoteLines.map(renderInlineMarkdown).join('<br>')}</p></blockquote>`);
            continue;
        }

        // GFM Table
        if (line.includes('|') && i + 1 < lines.length && isTableSeparatorLine(lines[i + 1])) {
            const headers = splitTableCells(line);
            i += 2;
            const rows = [];
            while (i < lines.length && lines[i].trim() && lines[i].includes('|')) {
                rows.push(splitTableCells(lines[i]));
                i += 1;
            }
            const thead = `<thead><tr>${headers.map(h => `<th>${renderInlineMarkdown(h)}</th>`).join('')}</tr></thead>`;
            const tbody = rows.length
                ? `<tbody>${rows.map(r => `<tr>${r.map(c => `<td>${renderInlineMarkdown(c)}</td>`).join('')}</tr>`).join('')}</tbody>`
                : '<tbody></tbody>';
            out.push(`<table>${thead}${tbody}</table>`);
            continue;
        }

        // Unordered list
        if (/^\s*[-*+]\s+/.test(line)) {
            const items = [];
            while (i < lines.length && /^\s*[-*+]\s+/.test(lines[i])) {
                items.push(`<li>${renderInlineMarkdown(lines[i].replace(/^\s*[-*+]\s+/, ''))}</li>`);
                i += 1;
            }
            out.push(`<ul>${items.join('')}</ul>`);
            continue;
        }

        // Ordered list
        if (/^\s*\d+\.\s+/.test(line)) {
            const items = [];
            while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
                items.push(`<li>${renderInlineMarkdown(lines[i].replace(/^\s*\d+\.\s+/, ''))}</li>`);
                i += 1;
            }
            out.push(`<ol>${items.join('')}</ol>`);
            continue;
        }

        // Paragraph (accumulate until blank line or next block construct)
        const paraLines = [];
        while (
            i < lines.length &&
            lines[i].trim() &&
            !/^```/.test(lines[i]) &&
            !/^#{1,6}\s+/.test(lines[i]) &&
            !/^\s*>\s?/.test(lines[i]) &&
            !/^\s*[-*+]\s+/.test(lines[i]) &&
            !/^\s*\d+\.\s+/.test(lines[i]) &&
            !/^\s*(?:---+|\*\*\*+|___+)\s*$/.test(lines[i]) &&
            !(lines[i].includes('|') && i + 1 < lines.length && isTableSeparatorLine(lines[i + 1]))
        ) {
            paraLines.push(lines[i]);
            i += 1;
        }
        out.push(`<p>${paraLines.map(renderInlineMarkdown).join('<br>')}</p>`);
    }

    return DOMPurify.sanitize(out.join('\n'));
}

/**
 * Create a safe DOM element populated exclusively via textContent (never innerHTML).
 * Designed for Vis.js tooltips and dynamic labels.
 */
function createSafeTextNode(tag = 'div', text = '', className = '') {
    const cleanTag = SAFE_TEXT_NODE_TAGS.has(String(tag || '').toLowerCase())
        ? String(tag).toLowerCase()
        : 'div';
    if (typeof document === 'undefined') {
        return { tagName: cleanTag.toUpperCase(), textContent: String(text ?? ''), className: String(className || '') };
    }
    const el = document.createElement(cleanTag);
    if (className) {
        el.className = String(className);
    }
    el.textContent = text === null || text === undefined ? '' : String(text);
    return el;
}

const PBWorkbench = {
    version: '3.1.0',
    DOMPurify,

    /**
     * Internal hook called by `app.js` once runtime handlers are initialized.
     */
    _bindAppRuntime(bindings = {}) {
        runtimeBindings = { ...runtimeBindings, ...bindings };

        // Flush any routes/tab hooks registered before app.js finished binding
        if (typeof runtimeBindings.registerRoutes === 'function' && pendingRouteDefs.length > 0) {
            const queued = pendingRouteDefs.splice(0, pendingRouteDefs.length);
            queued.forEach(defs => runtimeBindings.registerRoutes(defs));
        }
        if (typeof runtimeBindings.registerTabHooks === 'function' && pendingTabHooks.length > 0) {
            const queued = pendingTabHooks.splice(0, pendingTabHooks.length);
            queued.forEach(({ tabId, fn }) => runtimeBindings.registerTabHooks(tabId, fn));
        }
    },

    /**
     * Authenticated same-origin fetch wrapper.
     * Always enforces `credentials: 'same-origin'` and never leaks `?token=` query params.
     */
    async apiFetch(url, options = {}) {
        const cleanUrl = stripTokenQueryParam(url);
        const {
            silentAuth = false,
            autoToastError = false,
            ...fetchOptions
        } = options || {};

        const nextOptions = {
            ...fetchOptions,
            credentials: 'same-origin'
        };

        const fetcher = runtimeBindings.fetchImpl || (typeof window !== 'undefined' ? window.fetch.bind(window) : fetch);
        const res = await fetcher(cleanUrl, nextOptions);

        if (res.status === 401 && !silentAuth && typeof runtimeBindings.onUnauthorized === 'function') {
            runtimeBindings.onUnauthorized(res, cleanUrl);
        } else if (autoToastError && !res.ok) {
            const msg = await PBWorkbench.extractApiError(res, `Request failed (${res.status})`);
            PBWorkbench.showToast(msg, res.status === 403 || res.status === 409 ? 'warning' : 'error');
        }

        return res;
    },

    async extractApiError(res, fallback = 'Request failed.') {
        try {
            const cloned = typeof res?.clone === 'function' ? res.clone() : res;
            const data = await cloned.json();
            const cid = data?.correlation_id ? ` [ref: ${data.correlation_id}]` : '';
            if (Array.isArray(data?.detail)) {
                return data.detail.map(item => item?.msg || String(item)).join('; ') + cid;
            }
            if (data?.detail) return String(data.detail) + cid;
            if (data?.message) return String(data.message) + cid;
        } catch (_) {
            // Non-JSON error body
        }
        return fallback;
    },

    async apiJson(url, options = {}) {
        const res = await PBWorkbench.apiFetch(url, options);
        if (!res.ok) {
            const message = await PBWorkbench.extractApiError(res, `HTTP ${res.status}`);
            const err = new Error(message);
            err.status = res.status;
            err.response = res;
            throw err;
        }
        if (res.status === 204) return null;
        return res.json();
    },

    getContext() {
        const base = typeof runtimeBindings.getContext === 'function'
            ? (runtimeBindings.getContext() || {})
            : {};
        return {
            projectId: base.projectId || base.baseProject || 'default',
            sourceId: base.sourceId || '',
            branch: base.branch || 'main',
            userId: base.userId || 'default',
            rawBranch: base.rawBranch ?? base.branch ?? 'main',
            scopedId: base.scopedId || base.projectId || 'default',
            workingSetId: docScopeState.workingSetId,
            workingSetName: docScopeState.workingSetName,
            selectedDocKeys: [...docScopeState.selectedDocKeys],
            authorizedDocsCount: docScopeState.authorizedDocsCount,
            totalProjectDocs: docScopeState.totalProjectDocs,
            revokedCount: docScopeState.revokedCount
        };
    },

    setDocScope(scopeObj = {}, options = {}) {
        if (!scopeObj || typeof scopeObj !== 'object') {
            return PBWorkbench.getContext();
        }
        if ('workingSetId' in scopeObj || 'working_set_id' in scopeObj) {
            const rawId = scopeObj.workingSetId ?? scopeObj.working_set_id;
            docScopeState.workingSetId = rawId ? String(rawId) : null;
        }
        if ('workingSetName' in scopeObj || 'working_set_name' in scopeObj) {
            const rawName = scopeObj.workingSetName ?? scopeObj.working_set_name;
            docScopeState.workingSetName = rawName ? String(rawName) : '';
        }
        if ('selectedDocKeys' in scopeObj || 'selected_doc_keys' in scopeObj || 'doc_keys' in scopeObj) {
            const rawKeys = scopeObj.selectedDocKeys ?? scopeObj.selected_doc_keys ?? scopeObj.doc_keys;
            const normalized = normalizeStringArray(rawKeys);
            docScopeState.selectedDocKeys = Array.from(new Set(normalized));
        }
        if ('authorizedDocsCount' in scopeObj || 'authorized_docs_count' in scopeObj) {
            const count = Number(scopeObj.authorizedDocsCount ?? scopeObj.authorized_docs_count);
            docScopeState.authorizedDocsCount = Number.isFinite(count) && count >= 0 ? count : 0;
        }
        if ('totalProjectDocs' in scopeObj || 'total_project_docs' in scopeObj) {
            const total = Number(scopeObj.totalProjectDocs ?? scopeObj.total_project_docs);
            docScopeState.totalProjectDocs = Number.isFinite(total) && total >= 0 ? total : 0;
        }
        if ('revokedCount' in scopeObj || 'revoked_count' in scopeObj) {
            const revoked = Number(scopeObj.revokedCount ?? scopeObj.revoked_count);
            docScopeState.revokedCount = Number.isFinite(revoked) && revoked >= 0 ? revoked : 0;
        }
        if (!options?.silent) {
            PBWorkbench.notifyContextChanged();
        }
        return PBWorkbench.getContext();
    },

    clearDocScope(options = {}) {
        docScopeState.workingSetId = null;
        docScopeState.workingSetName = '';
        docScopeState.selectedDocKeys = [];
        docScopeState.revokedCount = 0;
        if (options?.keepCounts === false) {
            docScopeState.authorizedDocsCount = 0;
            docScopeState.totalProjectDocs = 0;
        }
        if (!options?.silent) {
            PBWorkbench.notifyContextChanged();
        }
        return PBWorkbench.getContext();
    },

    subscribeContext(fn) {
        if (typeof fn !== 'function') return () => {};
        contextListeners.add(fn);
        return () => {
            contextListeners.delete(fn);
        };
    },

    notifyContextChanged() {
        const snapshot = PBWorkbench.getContext();
        contextListeners.forEach(fn => {
            try {
                fn(snapshot);
            } catch (err) {
                console.warn('PBWorkbench context subscriber error:', err);
            }
        });
    },

    getAccount() {
        const raw = typeof runtimeBindings.getAccount === 'function'
            ? runtimeBindings.getAccount()
            : null;
        return normalizeAccount(raw);
    },

    async refreshAccount() {
        if (typeof runtimeBindings.refreshAccount === 'function') {
            return runtimeBindings.refreshAccount();
        }
        const res = await PBWorkbench.apiFetch('/auth/me', { silentAuth: true });
        if (!res.ok) return null;
        const data = await res.json();
        return normalizeAccount(data?.account || data);
    },

    subscribeAccount(fn) {
        if (typeof fn !== 'function') return () => {};
        accountListeners.add(fn);
        return () => {
            accountListeners.delete(fn);
        };
    },

    notifyAccountChanged(rawAccount) {
        const normalized = normalizeAccount(rawAccount ?? PBWorkbench.getAccount());
        accountListeners.forEach(fn => {
            try {
                fn(normalized);
            } catch (err) {
                console.warn('PBWorkbench account subscriber error:', err);
            }
        });
    },

    hasCapability(cap) {
        const account = PBWorkbench.getAccount();
        if (!account || !cap) return false;
        const target = String(cap).trim();
        const caps = Array.isArray(account.capabilities) ? account.capabilities : [];

        // `portal:only` is a least-privilege restriction, never granted via admin `*` wildcard
        if (target === 'portal:only') {
            if (caps.includes('portal:only')) return true;
            return account.role === 'reader' && (account.active_persona === 'client' || account.primary_persona === 'client');
        }

        // Accounts restricted by `portal:only` only get explicitly listed capabilities
        if (caps.includes('portal:only')) {
            return caps.includes(target);
        }

        // Admin wildcard grants all operational capabilities
        if (account.role === 'admin' || caps.includes('*')) {
            return true;
        }

        return caps.includes(target);
    },

    isPortalOnly() {
        return PBWorkbench.hasCapability('portal:only');
    },

    showToast(msg, type = 'info', durationMs = 4500) {
        if (typeof runtimeBindings.showToast === 'function') {
            runtimeBindings.showToast(msg, type, durationMs);
        }
    },

    confirmAction(opts = {}) {
        if (typeof runtimeBindings.confirmAction === 'function') {
            return runtimeBindings.confirmAction(opts);
        }
        return Promise.resolve(false);
    },

    escapeHTML(str) {
        if (typeof runtimeBindings.escapeHTML === 'function') {
            return runtimeBindings.escapeHTML(str);
        }
        return defaultEscapeHTML(str);
    },

    renderSafeMarkdown,
    createSafeTextNode,

    registerRoutes(routeDefs) {
        if (!routeDefs) return;
        if (typeof runtimeBindings.registerRoutes === 'function') {
            runtimeBindings.registerRoutes(routeDefs);
        } else {
            pendingRouteDefs.push(routeDefs);
        }
    },

    registerTabHooks(tabId, onActivateFn) {
        if (!tabId || typeof onActivateFn !== 'function') return () => {};
        if (typeof runtimeBindings.registerTabHooks === 'function') {
            return runtimeBindings.registerTabHooks(tabId, onActivateFn);
        }
        const entry = { tabId, fn: onActivateFn };
        pendingTabHooks.push(entry);
        return () => {
            const idx = pendingTabHooks.indexOf(entry);
            if (idx >= 0) pendingTabHooks.splice(idx, 1);
        };
    },

    navigateTo(path, opts = {}) {
        if (typeof runtimeBindings.navigateTo === 'function') {
            runtimeBindings.navigateTo(path, opts);
        }
    }
};

if (typeof window !== 'undefined') {
    window.PBWorkbench = PBWorkbench;
}
if (typeof globalThis !== 'undefined') {
    globalThis.PBWorkbench = PBWorkbench;
}

export { PBWorkbench, DOMPurify, renderSafeMarkdown, createSafeTextNode };
export default PBWorkbench;
