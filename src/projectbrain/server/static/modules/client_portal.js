/**
 * ProjectBrain v3.1 — Client & Executive Portal (`client_portal.js`)
 *
 * Implements M7 (`/app/portal`, `AC-ROLE-01`, Q3 LOCKED):
 * - Clean, non-technical stakeholder workspace with `en`/`vi`/`ja` language
 *   switcher (`i18n.js`). ZERO raw JSON `<pre>`, ZERO plugin/MCP/internal controls.
 * - Calls `GET /portal/summary?project_id=...`:
 *   - Executive Release Health & UAT Progress card + 1-Click Download Release
 *     Pack (.zip) via `GET /portal/release-pack.zip?project_id=...&release_tag=...`.
 *   - Approved Documents Reader: lists ONLY `active` + `approved`/`auto_approved`
 *     docs (`GET /sources/documents?status=active`), renders safe Markdown via
 *     `PBWorkbench.renderSafeMarkdown`, supports `.md`/`.docx` download, and
 *     includes a `client_visible` Comments panel (`<= 4000` chars).
 *   - Client Release Notes (`client_summary`) tab.
 *   - Client UAT Sign-off Panel (`POST /portal/uat/cycles/{cycle_id}/client-signoff`
 *     with `project_id`, `decision`, `notes <= 2000`; gracefully renders locked
 *     immutable state on `409 Conflict`).
 *   - Lazy `./feedback_widget.js` mount (automatically hides `👍`/`/rate` when
 *     `PBWorkbench.isPortalOnly() === true`, exposing only `👎 Góp ý / Báo sai`).
 */

import { PBWorkbench } from './workbench_bridge.js';
import { t, getLocale, setLocale, subscribeLocale, renderLocaleSwitcherHtml } from './i18n.js';

const STYLE_ID = 'pbClientPortalStyles';
const MAX_COMMENT_CHARS = 4000;
const MAX_SIGNOFF_NOTES_CHARS = 2000;
const esc = (v) => PBWorkbench.escapeHTML(v);

let hostContainer = null;
let initialized = false;
let contextDirty = false;
let lazyFeedbackPromise = null;

const state = {
    projectId: 'default',
    activeSection: 'overview', // overview | docs | notes | signoff
    summary: null,
    loadingSummary: false,
    summaryError: '',

    approvedDocs: [],
    loadingDocs: false,
    docSearch: '',
    selectedDocKey: '',
    selectedDocVersion: '',
    selectedDocBranch: 'main',
    selectedDocSourceId: '',
    selectedDocMeta: null,
    docContentMd: '',
    loadingDocContent: false,
    docContentError: '',

    comments: [],
    loadingComments: false,
    commentDraft: '',
    postingComment: false,

    // Map<cycleId, { decision, notes, submitting, locked }>
    signoffDrafts: new Map(),
    downloadingPack: false,
    downloadingDocFormat: ''
};

function injectStyles() {
    if (typeof document === 'undefined' || document.getElementById(STYLE_ID)) return;
    const style = document.createElement('style');
    style.id = STYLE_ID;
    style.textContent = `
        .cp-shell { display: flex; flex-direction: column; gap: 1rem; }
        .cp-header {
            display: flex; align-items: flex-start; justify-content: space-between;
            gap: 1rem; flex-wrap: wrap;
        }
        .cp-header-controls { display: flex; align-items: center; gap: 0.55rem; flex-wrap: wrap; }
        .cp-nav-pills { display: flex; align-items: center; gap: 0.45rem; flex-wrap: wrap; border-bottom: 1px solid var(--border-subtle); padding-bottom: 0.55rem; }
        .cp-nav-btn {
            display: inline-flex; align-items: center; gap: 0.45rem;
            padding: 0.5rem 0.9rem; border-radius: 999px;
            border: 1px solid var(--border-subtle); background: var(--bg-surface);
            color: var(--text-muted); font-size: 0.84rem; font-weight: 600; cursor: pointer;
            transition: all var(--transition);
        }
        .cp-nav-btn:hover { color: var(--text-primary); border-color: var(--border-strong); background: var(--bg-elevated); }
        .cp-nav-btn.is-active { background: var(--brand); color: var(--brand-on); border-color: var(--brand); }
        .cp-kpi-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(195px, 1fr)); gap: 0.8rem; }
        .cp-kpi-card {
            padding: 0.95rem 1.05rem; border-radius: var(--radius-md);
            border: 1px solid var(--border-subtle); background: var(--bg-surface);
            display: flex; flex-direction: column; gap: 0.35rem;
        }
        .cp-kpi-label { font-size: 0.76rem; color: var(--text-muted); font-weight: 600; }
        .cp-kpi-value { font-size: 1.55rem; font-weight: 800; font-family: var(--font-display); color: var(--text-primary); }
        .cp-pill {
            display: inline-flex; align-items: center; gap: 0.3rem;
            padding: 0.18rem 0.58rem; border-radius: 999px; font-size: 0.74rem; font-weight: 700;
            border: 1px solid var(--border-subtle); background: var(--bg-elevated); color: var(--text-primary);
        }
        .cp-pill-ok { background: var(--success-tint); color: var(--success); border-color: color-mix(in oklab, var(--success) 38%, transparent); }
        .cp-pill-warn { background: var(--amber-tint); color: var(--amber); border-color: color-mix(in oklab, var(--amber) 38%, transparent); }
        .cp-pill-danger { background: var(--danger-tint); color: var(--danger); border-color: color-mix(in oklab, var(--danger) 38%, transparent); }
        .cp-pill-info { background: var(--info-tint); color: var(--info); border-color: color-mix(in oklab, var(--info) 38%, transparent); }
        .cp-progress-track { height: 10px; border-radius: 999px; overflow: hidden; background: var(--bg-elevated); border: 1px solid var(--border-subtle); }
        .cp-progress-fill { height: 100%; background: var(--success); transition: width 260ms ease; }
        .cp-docs-grid { display: grid; grid-template-columns: minmax(260px, 320px) minmax(0, 1fr); gap: 1rem; align-items: start; }
        .cp-doc-list { display: flex; flex-direction: column; gap: 0.45rem; max-height: 620px; overflow-y: auto; }
        .cp-doc-item {
            width: 100%; text-align: left; padding: 0.7rem 0.8rem; border-radius: var(--radius-sm);
            border: 1px solid var(--border-subtle); background: var(--bg-canvas); color: var(--text-primary);
            cursor: pointer; display: flex; flex-direction: column; gap: 0.25rem;
        }
        .cp-doc-item:hover { border-color: var(--border-strong); background: var(--bg-elevated); }
        .cp-doc-item.is-selected { border-color: var(--brand); background: var(--brand-tint); }
        .cp-md-viewer {
            padding: 1.05rem 1.2rem; border-radius: var(--radius-sm);
            border: 1px solid var(--border-subtle); background: var(--bg-canvas);
            line-height: 1.65; font-size: 0.9rem; overflow-x: auto; max-height: 540px; overflow-y: auto;
        }
        .cp-md-viewer h1, .cp-md-viewer h2, .cp-md-viewer h3 { margin-top: 0.9rem; margin-bottom: 0.4rem; }
        .cp-md-viewer table { width: 100%; border-collapse: collapse; margin: 0.65rem 0; }
        .cp-md-viewer th, .cp-md-viewer td { border: 1px solid var(--border-subtle); padding: 0.42rem 0.6rem; }
        .cp-comment-list { display: flex; flex-direction: column; gap: 0.5rem; max-height: 300px; overflow-y: auto; }
        .cp-comment-card {
            padding: 0.65rem 0.8rem; border-radius: var(--radius-sm);
            border: 1px solid var(--border-subtle); background: var(--bg-canvas);
            display: flex; flex-direction: column; gap: 0.25rem; font-size: 0.84rem;
        }
        .cp-input, .cp-textarea, .cp-select {
            width: 100%; box-sizing: border-box;
            padding: 0.48rem 0.68rem; border-radius: var(--radius-sm);
            border: 1px solid var(--border-subtle); background: var(--bg-canvas);
            color: var(--text-primary); font-size: 0.85rem; font-family: var(--font-sans);
        }
        .cp-input:focus, .cp-textarea:focus, .cp-select:focus { outline: 2px solid color-mix(in oklab, var(--brand) 35%, transparent); border-color: var(--brand); }
        .cp-char-counter { font-size: 0.73rem; color: var(--text-muted); text-align: right; margin-top: 0.2rem; }
        .cp-char-counter.is-over { color: var(--danger); font-weight: 700; }
        .cp-cycle-list { display: flex; flex-direction: column; gap: 0.85rem; }
        .cp-cycle-card {
            padding: 1rem; border-radius: var(--radius-md);
            border: 1px solid var(--border-subtle); background: var(--bg-surface);
            display: flex; flex-direction: column; gap: 0.7rem;
        }
        .cp-decision-group { display: flex; gap: 0.5rem; flex-wrap: wrap; }
        .cp-decision-radio {
            display: inline-flex; align-items: center; gap: 0.4rem;
            padding: 0.42rem 0.8rem; border-radius: var(--radius-sm);
            border: 1px solid var(--border-subtle); background: var(--bg-canvas);
            cursor: pointer; font-size: 0.83rem; font-weight: 600;
        }
        .cp-decision-radio.is-checked { border-color: var(--brand); background: var(--brand-tint); color: var(--brand); }
        .cp-alert-err { padding: 0.65rem 0.85rem; border-radius: var(--radius-sm); background: var(--danger-tint); color: var(--danger); border: 1px solid color-mix(in oklab, var(--danger) 35%, transparent); font-size: 0.84rem; }
        .cp-alert-info { padding: 0.65rem 0.85rem; border-radius: var(--radius-sm); background: var(--info-tint); color: var(--text-primary); border: 1px solid color-mix(in oklab, var(--info) 35%, transparent); font-size: 0.84rem; }
        @media (max-width: 920px) { .cp-docs-grid { grid-template-columns: 1fr; } }
    `;
    document.head.appendChild(style);
}

function formatTs(ts) {
    if (!ts) return '—';
    const num = Number(ts);
    const dt = Number.isFinite(num) && num > 0
        ? new Date(num > 1e11 ? num : num * 1000)
        : new Date(ts);
    return Number.isNaN(dt.getTime()) ? String(ts) : dt.toLocaleString();
}

function isApprovedActiveDoc(doc) {
    if (!doc || typeof doc !== 'object') return false;
    const st = String(doc.status || 'active').trim().toLowerCase();
    const ap = String(doc.approval_status || 'approved').trim().toLowerCase();
    return st === 'active' && (ap === 'approved' || ap === 'auto_approved');
}

function getReleaseNotesEntries() {
    const s = state.summary;
    if (!s) return [];
    const list = [];
    if (Array.isArray(s.release_notes)) {
        s.release_notes.forEach(item => {
            if (item && typeof item === 'object') list.push(item);
            else if (typeof item === 'string' && item.trim()) list.push({ title: 'Release Summary', client_summary: item });
        });
    } else if (Array.isArray(s.client_release_notes)) {
        s.client_release_notes.forEach(item => {
            if (item && typeof item === 'object') list.push(item);
        });
    } else if (s.release_notes && typeof s.release_notes === 'object') {
        list.push(s.release_notes);
    } else if (typeof s.client_summary === 'string' && s.client_summary.trim()) {
        list.push({
            title: `Release ${s.release_tag || ''}`.trim(),
            release_tag: s.release_tag || '',
            client_summary: s.client_summary
        });
    }
    return list;
}

function getUatCyclesFromSummary() {
    const s = state.summary;
    if (!s) return [];
    const raw = s.uat_cycles || s.signoff_cycles || s.cycles || [];
    return Array.isArray(raw) ? raw : [];
}

function getCycleDraft(cycle) {
    const cid = String(cycle?.id || cycle?.cycle_id || '');
    if (!state.signoffDrafts.has(cid)) {
        state.signoffDrafts.set(cid, {
            decision: 'approved',
            notes: '',
            submitting: false,
            locked: Boolean(cycle?.client_signoff_status)
        });
    }
    const draft = state.signoffDrafts.get(cid);
    if (cycle?.client_signoff_status) {
        draft.locked = true;
    }
    return draft;
}

// =========================================================================
// Data Loaders & Mutations
// =========================================================================

async function loadPortalSummary() {
    state.loadingSummary = true;
    state.summaryError = '';
    renderMain();
    try {
        const params = new URLSearchParams({ project_id: state.projectId || 'default' });
        state.summary = await PBWorkbench.apiJson(`/portal/summary?${params.toString()}`);
    } catch (err) {
        state.summaryError = err?.message || t('common.error', 'Failed to load portal summary.');
        state.summary = null;
    } finally {
        state.loadingSummary = false;
        renderMain();
    }
}

async function loadApprovedDocuments() {
    state.loadingDocs = true;
    renderMain();
    try {
        const params = new URLSearchParams({
            project_id: state.projectId || 'default',
            status: 'active'
        });
        const data = await PBWorkbench.apiJson(`/sources/documents?${params.toString()}`);
        const rawDocs = Array.isArray(data?.documents) ? data.documents : (Array.isArray(data) ? data : []);
        state.approvedDocs = rawDocs.filter(isApprovedActiveDoc);
    } catch (_) {
        const fallback = Array.isArray(state.summary?.approved_documents) ? state.summary.approved_documents : [];
        state.approvedDocs = fallback.filter(isApprovedActiveDoc);
    } finally {
        state.loadingDocs = false;
        if (state.approvedDocs.length > 0 && !state.approvedDocs.some(d => d.doc_key === state.selectedDocKey)) {
            const first = state.approvedDocs[0];
            await selectDocument(first);
        } else {
            renderMain();
        }
    }
}

async function selectDocument(doc) {
    if (!doc) return;
    state.selectedDocKey = doc.doc_key;
    state.selectedDocVersion = doc.version || 'v1';
    state.selectedDocBranch = doc.branch || 'main';
    state.selectedDocSourceId = doc.source_id || '';
    state.selectedDocMeta = doc;
    state.docContentMd = '';
    state.docContentError = '';
    state.comments = [];
    renderMain();
    await Promise.allSettled([loadSelectedDocContent(), loadSelectedDocComments()]);
}

async function loadSelectedDocContent() {
    if (!state.selectedDocKey || !state.selectedDocVersion) return;
    state.loadingDocContent = true;
    state.docContentError = '';
    renderMain();
    try {
        const params = new URLSearchParams({
            project_id: state.projectId || 'default',
            branch: state.selectedDocBranch || 'main',
            format: 'markdown',
            unit_offset: '0',
            unit_limit: '200'
        });
        if (state.selectedDocSourceId) {
            params.set('source_id', state.selectedDocSourceId);
        }
        const data = await PBWorkbench.apiJson(
            `/sources/documents/${encodeURIComponent(state.selectedDocKey)}/versions/${encodeURIComponent(state.selectedDocVersion)}/content?${params.toString()}`
        );
        if (typeof data?.markdown_content === 'string' && data.markdown_content.trim()) {
            state.docContentMd = data.markdown_content;
        } else if (Array.isArray(data?.units)) {
            state.docContentMd = data.units.map(u => u.markdown_text || u.content || '').filter(Boolean).join('\n\n');
        } else {
            state.docContentMd = '';
        }
    } catch (err) {
        state.docContentError = err?.message || 'Unable to load document contents.';
        state.docContentMd = '';
    } finally {
        state.loadingDocContent = false;
        renderMain();
    }
}

async function loadSelectedDocComments() {
    if (!state.selectedDocKey || !state.selectedDocVersion) return;
    state.loadingComments = true;
    renderMain();
    try {
        const params = new URLSearchParams({
            project_id: state.projectId || 'default',
            branch: state.selectedDocBranch || 'main',
            visibility: 'client_visible'
        });
        if (state.selectedDocSourceId) {
            params.set('source_id', state.selectedDocSourceId);
        }
        const data = await PBWorkbench.apiJson(
            `/sources/documents/${encodeURIComponent(state.selectedDocKey)}/versions/${encodeURIComponent(state.selectedDocVersion)}/comments?${params.toString()}`
        );
        const list = Array.isArray(data?.comments) ? data.comments : (Array.isArray(data) ? data : []);
        state.comments = list.filter(c => String(c.visibility || 'client_visible').toLowerCase() === 'client_visible');
    } catch (_) {
        state.comments = [];
    } finally {
        state.loadingComments = false;
        renderMain();
    }
}

async function postClientComment() {
    if (!state.selectedDocKey || !state.selectedDocVersion) return;
    const body = String(state.commentDraft || '').trim();
    if (!body) return;
    if (body.length > MAX_COMMENT_CHARS) {
        PBWorkbench.showToast(`Comment exceeds ${MAX_COMMENT_CHARS} characters.`, 'warning');
        return;
    }

    state.postingComment = true;
    renderMain();
    try {
        await PBWorkbench.apiJson(
            `/sources/documents/${encodeURIComponent(state.selectedDocKey)}/versions/${encodeURIComponent(state.selectedDocVersion)}/comments`,
            {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    project_id: state.projectId || 'default',
                    branch: state.selectedDocBranch || 'main',
                    source_id: state.selectedDocSourceId || undefined,
                    visibility: 'client_visible',
                    body
                })
            }
        );
        state.commentDraft = '';
        PBWorkbench.showToast('Comment posted.', 'success', 2600);
        await loadSelectedDocComments();
    } catch (err) {
        PBWorkbench.showToast(err?.message || 'Failed to post comment.', 'error');
    } finally {
        state.postingComment = false;
        renderMain();
    }
}

async function downloadDocumentFormat(format) {
    if (!state.selectedDocKey || !state.selectedDocVersion) return;
    state.downloadingDocFormat = format;
    renderMain();
    try {
        const params = new URLSearchParams({
            project_id: state.projectId || 'default',
            branch: state.selectedDocBranch || 'main',
            format: format === 'docx' ? 'docx' : 'md',
            include_cover: 'true'
        });
        if (state.selectedDocSourceId) {
            params.set('source_id', state.selectedDocSourceId);
        }
        const url = `/sources/documents/${encodeURIComponent(state.selectedDocKey)}/versions/${encodeURIComponent(state.selectedDocVersion)}/download?${params.toString()}`;
        const res = await PBWorkbench.apiFetch(url);
        if (!res.ok) {
            const msg = await PBWorkbench.extractApiError(res, `Download failed (${res.status})`);
            throw new Error(msg);
        }
        const blob = await res.blob();
        const objUrl = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = objUrl;
        a.download = `${state.selectedDocKey}-${state.selectedDocVersion}.${format === 'docx' ? 'docx' : 'md'}`;
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(objUrl), 1500);
    } catch (err) {
        PBWorkbench.showToast(err?.message || 'Failed to download document.', 'error');
    } finally {
        state.downloadingDocFormat = '';
        renderMain();
    }
}

async function downloadReleasePack() {
    state.downloadingPack = true;
    renderMain();
    try {
        const params = new URLSearchParams({
            project_id: state.projectId || 'default'
        });
        const tag = state.summary?.release_tag || state.summary?.release_health?.release_tag || '';
        if (tag) params.set('release_tag', tag);

        const res = await PBWorkbench.apiFetch(`/portal/release-pack.zip?${params.toString()}`);
        if (!res.ok) {
            const msg = await PBWorkbench.extractApiError(res, `Release pack download failed (${res.status})`);
            throw new Error(msg);
        }
        const blob = await res.blob();
        const objUrl = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = objUrl;
        a.download = `${state.projectId || 'project'}-release-pack${tag ? `-${tag}` : ''}.zip`;
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(objUrl), 1500);
        PBWorkbench.showToast(`Downloaded ${a.download}`, 'success', 3000);
    } catch (err) {
        PBWorkbench.showToast(err?.message || 'Failed to download release pack.', 'error');
    } finally {
        state.downloadingPack = false;
        renderMain();
    }
}

async function submitClientSignoff(cycle) {
    const cycleId = String(cycle?.id || cycle?.cycle_id || '');
    if (!cycleId) return;
    const draft = getCycleDraft(cycle);
    if (draft.locked) return;

    const notes = String(draft.notes || '').trim();
    if (notes.length > MAX_SIGNOFF_NOTES_CHARS) {
        PBWorkbench.showToast(`Sign-off notes exceed ${MAX_SIGNOFF_NOTES_CHARS} characters.`, 'warning');
        return;
    }

    draft.submitting = true;
    renderMain();
    try {
        await PBWorkbench.apiJson(`/portal/uat/cycles/${encodeURIComponent(cycleId)}/client-signoff`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                project_id: state.projectId || 'default',
                decision: draft.decision || 'approved',
                notes,
                client_signoff_notes: notes
            })
        });
        draft.locked = true;
        PBWorkbench.showToast('Client UAT sign-off recorded.', 'success', 3400);
        await loadPortalSummary();
    } catch (err) {
        if (err?.status === 409) {
            draft.locked = true;
            PBWorkbench.showToast(
                t('portal.signoff.lockedHint', 'Client sign-off is already locked for this cycle.'),
                'warning',
                4500
            );
            await loadPortalSummary();
        } else {
            PBWorkbench.showToast(err?.message || 'Failed to submit Client UAT sign-off.', 'error');
        }
    } finally {
        draft.submitting = false;
        renderMain();
    }
}

async function mountPortalFeedbackWidget() {
    const slot = hostContainer?.querySelector('#portalFeedbackWidgetSlot');
    if (!slot) return;
    try {
        if (!lazyFeedbackPromise) {
            lazyFeedbackPromise = import('./feedback_widget.js').catch(() => null);
        }
        const mod = await lazyFeedbackPromise;
        const mountFn = mod?.mountFeedbackWidget || mod?.renderFeedbackWidget || mod?.default?.mountFeedbackWidget || mod?.default;
        if (typeof mountFn !== 'function') return;

        const notesList = getReleaseNotesEntries();
        const activeSummaryMd = notesList[0]?.client_summary || notesList[0]?.markdown_content || state.docContentMd || '';

        mountFn(slot, {
            projectId: state.projectId || 'default',
            sourceSurface: 'client_portal',
            queryText: state.selectedDocKey
                ? `Approved Document ${state.selectedDocKey}@${state.selectedDocVersion}`
                : `Client Portal Summary (${state.projectId})`,
            aiAnswer: activeSummaryMd,
            aiOriginalAnswer: activeSummaryMd,
            docKey: state.selectedDocKey || '',
            docVersion: state.selectedDocVersion || '',
            appliedLearnedRules: Array.isArray(state.summary?.applied_learned_rules)
                ? state.summary.applied_learned_rules
                : [],
            onFeedbackSubmitted: () => {
                PBWorkbench.showToast('Feedback submitted for internal review.', 'success', 3200);
            }
        });
    } catch (err) {
        console.warn('Client Portal feedback widget lazy mount skipped:', err);
    }
}

// =========================================================================
// Section Renderers (ZERO <pre> JSON, ZERO internal/MCP/plugin controls)
// =========================================================================

function renderOverviewSectionHtml() {
    const s = state.summary || {};
    const health = s.release_health || s.release_readiness || {};
    const uat = health.uat_summary || s.uat_progress || s.uat_summary || s.uat_metrics || {};
    const passRateRaw = uat.overall_pass_rate ?? health.overall_pass_rate ?? s.overall_pass_rate ?? 0;
    const passRate = Number.isFinite(Number(passRateRaw)) ? Math.max(0, Math.min(100, Number(passRateRaw))) : 0;
    const cycles = getUatCyclesFromSummary();
    const readyCyclesCount = cycles.filter(c => {
        const st = String(c.status || '').toLowerCase();
        return !c.client_signoff_status && (st === 'signoff_ready' || st === 'signed_off');
    }).length;
    const verdict = String(health.verdict || health.decision || s.health_status || s.verdict || 'In Verification');
    const releaseTag = health.release_tag || s.release_tag || '';
    const featureGroups = Array.isArray(uat.by_feature)
        ? uat.by_feature
        : (Array.isArray(s.feature_progress) ? s.feature_progress : []);

    return `
        <div class="card" style="display:flex;align-items:center;justify-content:space-between;gap:1rem;flex-wrap:wrap;">
            <div>
                <div style="display:flex;align-items:center;gap:0.5rem;flex-wrap:wrap;">
                    <h3 style="margin:0;font-size:1.05rem;">
                        <i class="fa-solid fa-heart-pulse" aria-hidden="true" style="color:var(--brand);"></i>
                        ${esc(t('portal.health.title', 'Executive Release Health'))}
                    </h3>
                    ${releaseTag ? `<span class="cp-pill cp-pill-info">${esc(releaseTag)}</span>` : ''}
                    <span class="cp-pill ${verdict.toUpperCase().includes('GO') && !verdict.toUpperCase().includes('NO') ? 'cp-pill-ok' : 'cp-pill-warn'}">${esc(verdict)}</span>
                </div>
                <p class="description-text" style="margin:0.25rem 0 0 0;">
                    ${esc(s.executive_message || t('portal.subtitle', 'Approved deliverables, release progress, client summaries, downloadable release packs, and UAT sign-off.'))}
                </p>
            </div>
            <button type="button" class="btn btn-primary" data-cp-action="download-pack" ${state.downloadingPack ? 'disabled' : ''}>
                <i class="fa-solid ${state.downloadingPack ? 'fa-spinner fa-spin' : 'fa-file-zipper'}" aria-hidden="true"></i>
                ${esc(state.downloadingPack
                    ? t('portal.health.downloadingPack', 'Preparing Release Pack...')
                    : t('portal.health.downloadPack', 'Download Release Pack (.zip)'))}
            </button>
        </div>

        <div class="cp-kpi-grid">
            <div class="cp-kpi-card">
                <span class="cp-kpi-label">${esc(t('portal.health.overallPass', 'Overall Pass Rate'))}</span>
                <span class="cp-kpi-value">${esc(passRate.toFixed(1))}%</span>
                <div class="cp-progress-track"><div class="cp-progress-fill" style="width:${esc(passRate)}%"></div></div>
            </div>
            <div class="cp-kpi-card">
                <span class="cp-kpi-label">${esc(t('portal.health.approvedDocsCount', 'Approved Documents'))}</span>
                <span class="cp-kpi-value">${esc(state.approvedDocs.length || s.approved_docs_count || 0)}</span>
                <span style="font-size:0.75rem;color:var(--text-muted);">${esc(t('portal.docs.approvedBadge', 'Approved'))}</span>
            </div>
            <div class="cp-kpi-card">
                <span class="cp-kpi-label">${esc(t('portal.health.signoffReadyCount', 'Cycles Ready for Sign-Off'))}</span>
                <span class="cp-kpi-value">${esc(readyCyclesCount)}</span>
                <span style="font-size:0.75rem;color:var(--text-muted);">${esc(t('portal.nav.signoff', 'UAT Sign-Off'))}</span>
            </div>
        </div>

        ${featureGroups.length > 0 ? `
            <div class="card" style="display:flex;flex-direction:column;gap:0.65rem;">
                <h4 style="margin:0;font-size:0.94rem;"><i class="fa-solid fa-bars-progress" aria-hidden="true" style="color:var(--brand);"></i> ${esc(t('portal.health.uatProgress', 'UAT Verification Progress'))}</h4>
                <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:0.7rem;">
                    ${featureGroups.map((fg) => {
                        const rate = Number(fg.pass_rate ?? 0);
                        const safeRate = Number.isFinite(rate) ? Math.max(0, Math.min(100, rate)) : 0;
                        return `
                            <div style="padding:0.65rem 0.75rem;border-radius:var(--radius-sm);border:1px solid var(--border-subtle);background:var(--bg-canvas);display:flex;flex-direction:column;gap:0.3rem;">
                                <div style="display:flex;justify-content:space-between;font-size:0.83rem;font-weight:600;">
                                    <span>${esc(fg.feature || fg.group || fg.name || 'Capability')}</span>
                                    <span>${esc(safeRate.toFixed(0))}%</span>
                                </div>
                                <div class="cp-progress-track"><div class="cp-progress-fill" style="width:${esc(safeRate)}%"></div></div>
                                <div style="font-size:0.74rem;color:var(--text-muted);">
                                    ${esc(`${fg.passed ?? 0} / ${fg.total ?? 0} passed`)}
                                </div>
                            </div>
                        `;
                    }).join('')}
                </div>
            </div>
        ` : ''}

        <div class="card" style="display:flex;flex-direction:column;gap:0.45rem;">
            <h4 style="margin:0;font-size:0.94rem;">
                <i class="fa-solid fa-comment-dots" aria-hidden="true" style="color:var(--brand);"></i>
                ${esc(t('portal.feedback.title', 'Report an Issue or Suggestion'))}
            </h4>
            <p class="description-text" style="margin:0;">
                ${esc(t('portal.feedback.hint', 'Spotted inaccurate information in a deliverable or summary? Submit a client correction for review.'))}
            </p>
            <div id="portalFeedbackWidgetSlot"></div>
        </div>
    `;
}

function renderDocsSectionHtml() {
    const q = String(state.docSearch || '').trim().toLowerCase();
    const filteredDocs = q
        ? state.approvedDocs.filter(d =>
            String(d.title || '').toLowerCase().includes(q)
            || String(d.doc_key || '').toLowerCase().includes(q)
            || String(d.doc_role || '').toLowerCase().includes(q)
        )
        : state.approvedDocs;

    const selected = state.approvedDocs.find(d => d.doc_key === state.selectedDocKey) || state.selectedDocMeta;
    const commentLen = String(state.commentDraft || '').length;

    return `
        <div class="cp-docs-grid">
            <div class="card" style="display:flex;flex-direction:column;gap:0.65rem;">
                <div style="display:flex;align-items:center;justify-content:space-between;gap:0.4rem;">
                    <h3 style="margin:0;font-size:0.95rem;"><i class="fa-solid fa-folder-open" aria-hidden="true" style="color:var(--brand);"></i> ${esc(t('portal.docs.title', 'Approved Deliverables'))}</h3>
                    <span class="cp-pill cp-pill-ok">${esc(state.approvedDocs.length)}</span>
                </div>
                <input type="search" id="cpDocSearchInput" class="cp-input" value="${esc(state.docSearch)}"
                    placeholder="${esc(t('portal.docs.searchPlaceholder', 'Search approved documents...'))}" />
                <div class="cp-doc-list">
                    ${state.loadingDocs ? `<div class="loader"><i class="fa-solid fa-spinner fa-spin"></i> ${esc(t('common.loading', 'Loading...'))}</div>` : ''}
                    ${!state.loadingDocs && filteredDocs.length === 0 ? `<div class="placeholder-item">${esc(t('portal.docs.empty', 'No approved documents are currently published for this project.'))}</div>` : ''}
                    ${filteredDocs.map((doc) => {
                        const isSel = doc.doc_key === state.selectedDocKey;
                        return `
                            <button type="button" class="cp-doc-item ${isSel ? 'is-selected' : ''}"
                                data-cp-action="select-doc" data-doc-key="${esc(doc.doc_key)}">
                                <div style="display:flex;align-items:center;justify-content:space-between;gap:0.35rem;">
                                    <strong style="font-size:0.85rem;">${esc(doc.title || doc.doc_key)}</strong>
                                    <span class="cp-pill cp-pill-ok">${esc(doc.version || 'v1')}</span>
                                </div>
                                <div style="display:flex;align-items:center;gap:0.4rem;flex-wrap:wrap;font-size:0.73rem;color:var(--text-muted);">
                                    <span>${esc(doc.doc_role || 'document')}</span>
                                    <span>·</span>
                                    <span>${esc(t('portal.docs.approvedBadge', 'Approved'))}</span>
                                </div>
                            </button>
                        `;
                    }).join('')}
                </div>
            </div>

            <div style="display:flex;flex-direction:column;gap:0.85rem;">
                ${!selected ? `
                    <div class="card"><div class="placeholder-item">${esc(t('portal.docs.selectPrompt', 'Select an approved document from the list to read its contents, download, or leave client feedback.'))}</div></div>
                ` : `
                    <div class="card" style="display:flex;flex-direction:column;gap:0.75rem;">
                        <div style="display:flex;align-items:flex-start;justify-content:space-between;gap:0.75rem;flex-wrap:wrap;">
                            <div>
                                <h3 style="margin:0;font-size:1.02rem;">${esc(selected.title || selected.doc_key)}</h3>
                                <div style="display:flex;align-items:center;gap:0.4rem;margin-top:0.25rem;flex-wrap:wrap;">
                                    <span class="cp-pill cp-pill-ok">${esc(t('portal.docs.approvedBadge', 'Approved'))}</span>
                                    <span class="cp-pill">${esc(selected.version || state.selectedDocVersion || 'v1')}</span>
                                    ${selected.updated_at ? `<span style="font-size:0.74rem;color:var(--text-muted);">${esc(t('common.updatedAt', 'Updated'))}: ${esc(formatTs(selected.updated_at))}</span>` : ''}
                                </div>
                            </div>
                            <div style="display:flex;align-items:center;gap:0.45rem;flex-wrap:wrap;">
                                <button type="button" class="btn btn-secondary btn-sm" data-cp-action="download-doc" data-format="md" ${state.downloadingDocFormat ? 'disabled' : ''}>
                                    <i class="fa-solid ${state.downloadingDocFormat === 'md' ? 'fa-spinner fa-spin' : 'fa-file-lines'}" aria-hidden="true"></i>
                                    ${esc(t('portal.docs.downloadMd', 'Download Markdown (.md)'))}
                                </button>
                                <button type="button" class="btn btn-primary btn-sm" data-cp-action="download-doc" data-format="docx" ${state.downloadingDocFormat ? 'disabled' : ''}>
                                    <i class="fa-solid ${state.downloadingDocFormat === 'docx' ? 'fa-spinner fa-spin' : 'fa-file-word'}" aria-hidden="true"></i>
                                    ${esc(t('portal.docs.downloadDocx', 'Download Word (.docx)'))}
                                </button>
                            </div>
                        </div>

                        ${state.docContentError ? `<div class="cp-alert-err">${esc(state.docContentError)}</div>` : ''}
                        ${state.loadingDocContent ? `<div class="loader"><i class="fa-solid fa-spinner fa-spin"></i> ${esc(t('common.loading', 'Loading...'))}</div>` : `
                            <div class="cp-md-viewer">
                                ${state.docContentMd ? PBWorkbench.renderSafeMarkdown(state.docContentMd) : `<div class="placeholder-item">${esc(t('common.empty', 'No items found.'))}</div>`}
                            </div>
                        `}
                    </div>

                    <div class="card" style="display:flex;flex-direction:column;gap:0.7rem;">
                        <div style="display:flex;align-items:center;justify-content:space-between;gap:0.5rem;flex-wrap:wrap;">
                            <h4 style="margin:0;font-size:0.93rem;">
                                <i class="fa-regular fa-comments" aria-hidden="true" style="color:var(--brand);"></i>
                                ${esc(t('portal.comments.title', 'Client Comments'))} (${esc(state.comments.length)})
                            </h4>
                            <span class="cp-pill cp-pill-info">${esc(t('portal.comments.visibilityNotice', 'Visible to client & project delivery team (client_visible)'))}</span>
                        </div>

                        <div class="cp-comment-list">
                            ${state.loadingComments ? `<div class="loader"><i class="fa-solid fa-spinner fa-spin"></i> ${esc(t('common.loading', 'Loading...'))}</div>` : ''}
                            ${!state.loadingComments && state.comments.length === 0 ? `<div class="placeholder-item">${esc(t('portal.comments.empty', 'No client comments on this document version yet.'))}</div>` : ''}
                            ${state.comments.map((c) => `
                                <div class="cp-comment-card">
                                    <div style="display:flex;align-items:center;justify-content:space-between;gap:0.4rem;">
                                        <strong>${esc(c.author_display_name || c.author_username || c.username || 'Stakeholder')}</strong>
                                        <span style="font-size:0.73rem;color:var(--text-muted);">${esc(formatTs(c.created_at))}</span>
                                    </div>
                                    <div style="white-space:pre-wrap;word-break:break-word;">${esc(c.body || '')}</div>
                                </div>
                            `).join('')}
                        </div>

                        <form id="cpCommentForm" style="display:flex;flex-direction:column;gap:0.4rem;">
                            <textarea id="cpCommentBody" class="cp-textarea" rows="3" maxlength="${MAX_COMMENT_CHARS}" required
                                placeholder="${esc(t('portal.comments.placeholder', 'Add a question, clarification, or acceptance note (max 4,000 characters)...'))}">${esc(state.commentDraft)}</textarea>
                            <div style="display:flex;align-items:center;justify-content:space-between;gap:0.5rem;">
                                <span id="cpCommentCounter" class="cp-char-counter ${commentLen > MAX_COMMENT_CHARS ? 'is-over' : ''}">
                                    ${esc(t('common.charsCount', { count: commentLen, max: MAX_COMMENT_CHARS }, `${commentLen} / ${MAX_COMMENT_CHARS} characters`))}
                                </span>
                                <button type="submit" class="btn btn-primary btn-sm" ${state.postingComment || commentLen > MAX_COMMENT_CHARS ? 'disabled' : ''}>
                                    <i class="fa-solid ${state.postingComment ? 'fa-spinner fa-spin' : 'fa-paper-plane'}" aria-hidden="true"></i>
                                    ${esc(t('portal.comments.post', 'Post Comment'))}
                                </button>
                            </div>
                        </form>
                    </div>
                `}
            </div>
        </div>
    `;
}

function renderReleaseNotesSectionHtml() {
    const notes = getReleaseNotesEntries();
    return `
        <div class="card" style="display:flex;flex-direction:column;gap:0.85rem;">
            <h3 style="margin:0;font-size:0.98rem;">
                <i class="fa-solid fa-scroll" aria-hidden="true" style="color:var(--brand);"></i>
                ${esc(t('portal.notes.title', 'Client Release Summaries'))}
            </h3>
            ${notes.length === 0 ? `<div class="placeholder-item">${esc(t('portal.notes.empty', 'No client release summaries have been published yet.'))}</div>` : notes.map((entry) => {
                const md = entry.client_summary || entry.summary_markdown || entry.markdown_content || entry.body || '';
                const tag = entry.release_tag || entry.version || '';
                return `
                    <article style="padding:0.9rem;border-radius:var(--radius-sm);border:1px solid var(--border-subtle);background:var(--bg-surface);display:flex;flex-direction:column;gap:0.5rem;">
                        <div style="display:flex;align-items:center;justify-content:space-between;gap:0.5rem;flex-wrap:wrap;">
                            <h4 style="margin:0;font-size:0.95rem;">${esc(entry.title || `Release ${tag || 'Summary'}`)}</h4>
                            <div style="display:flex;gap:0.4rem;align-items:center;">
                                ${tag ? `<span class="cp-pill cp-pill-info">${esc(tag)}</span>` : ''}
                                ${entry.updated_at || entry.created_at ? `<span style="font-size:0.74rem;color:var(--text-muted);">${esc(formatTs(entry.updated_at || entry.created_at))}</span>` : ''}
                            </div>
                        </div>
                        <div class="cp-md-viewer" style="max-height:none;">${md ? PBWorkbench.renderSafeMarkdown(md) : ''}</div>
                    </article>
                `;
            }).join('')}
        </div>
    `;
}

function renderSignoffSectionHtml() {
    const cycles = getUatCyclesFromSummary();
    return `
        <div class="card">
            <h3 style="margin:0;font-size:0.98rem;">
                <i class="fa-solid fa-clipboard-check" aria-hidden="true" style="color:var(--brand);"></i>
                ${esc(t('portal.signoff.title', 'Client UAT Acceptance Sign-Off'))}
            </h3>
            <p class="description-text" style="margin:0.2rem 0 0 0;">
                ${esc(t('portal.signoff.subtitle', 'Review completed UAT cycles and record your official acceptance decision.'))}
            </p>
        </div>

        ${cycles.length === 0 ? `<div class="card"><div class="placeholder-item">${esc(t('portal.signoff.empty', 'No UAT cycles are available in this project yet.'))}</div></div>` : `
            <div class="cp-cycle-list">
                ${cycles.map((cycle) => {
                    const cid = String(cycle.id || cycle.cycle_id || '');
                    const draft = getCycleDraft(cycle);
                    const cstatus = String(cycle.status || '').toLowerCase();
                    const ctype = String(cycle.cycle_type || 'uat').toLowerCase();
                    const isSigned = Boolean(cycle.client_signoff_status || draft.locked);
                    const canSign = !isSigned && ['uat', 'release_gate'].includes(ctype) && ['signoff_ready', 'signed_off'].includes(cstatus);
                    const signedStatus = String(cycle.client_signoff_status || '').toLowerCase();
                    const signedPillCls = signedStatus === 'approved'
                        ? 'cp-pill-ok'
                        : (signedStatus === 'rejected' ? 'cp-pill-danger' : 'cp-pill-warn');
                    const notesLen = String(draft.notes || '').length;

                    return `
                        <div class="cp-cycle-card" data-cycle-id="${esc(cid)}">
                            <div style="display:flex;align-items:flex-start;justify-content:space-between;gap:0.75rem;flex-wrap:wrap;">
                                <div>
                                    <div style="display:flex;align-items:center;gap:0.45rem;flex-wrap:wrap;">
                                        <strong style="font-size:0.96rem;">${esc(cycle.title || cycle.name || cycle.cycle_code || cid)}</strong>
                                        ${cycle.cycle_code ? `<span class="cp-pill">${esc(cycle.cycle_code)}</span>` : ''}
                                        ${cycle.retest_count > 0 ? `<span class="cp-pill cp-pill-info">Retest #${esc(cycle.retest_count)}</span>` : ''}
                                    </div>
                                    <div style="font-size:0.78rem;color:var(--text-muted);margin-top:0.25rem;">
                                        QC Status: <strong>${esc(cycle.status || 'in_progress')}</strong>
                                        ${cycle.signoff_by ? ` · QC Signed by ${esc(cycle.signoff_by)}` : ''}
                                        ${cycle.pass_rate !== undefined && cycle.pass_rate !== null ? ` · Pass Rate: <strong>${esc(Number(cycle.pass_rate).toFixed(1))}%</strong>` : ''}
                                    </div>
                                </div>
                                ${isSigned ? `
                                    <span class="cp-pill ${esc(signedPillCls)}">
                                        <i class="fa-solid fa-lock" aria-hidden="true"></i>
                                        ${esc(t('portal.signoff.locked', 'Signed & Locked'))}${signedStatus ? ` (${esc(signedStatus.toUpperCase())})` : ''}
                                    </span>
                                ` : ''}
                            </div>

                            ${isSigned ? `
                                <div class="cp-alert-info">
                                    <div>
                                        <strong>${esc(t('portal.signoff.locked', 'Signed & Locked'))}</strong>
                                        ${cycle.client_signoff_by ? ` — ${esc(cycle.client_signoff_by)}` : ''}
                                        ${cycle.client_signoff_at ? ` · ${esc(formatTs(cycle.client_signoff_at))}` : ''}
                                    </div>
                                    ${cycle.client_signoff_notes ? `<div style="margin-top:0.3rem;">${esc(cycle.client_signoff_notes)}</div>` : ''}
                                    <div style="font-size:0.75rem;color:var(--text-muted);margin-top:0.3rem;">
                                        ${esc(t('portal.signoff.lockedHint', 'Client sign-off is immutable once submitted. A new regression cycle must be cloned to re-sign.'))}
                                    </div>
                                </div>
                            ` : canSign ? `
                                <form class="cp-signoff-form" data-cycle-id="${esc(cid)}" style="display:flex;flex-direction:column;gap:0.65rem;">
                                    <div class="cp-decision-group" role="radiogroup" aria-label="Client Sign-Off Decision">
                                        ${[
                                            { val: 'approved', label: t('portal.signoff.approve', 'Approve'), icon: 'fa-circle-check' },
                                            { val: 'conditional', label: t('portal.signoff.conditional', 'Conditional'), icon: 'fa-circle-exclamation' },
                                            { val: 'rejected', label: t('portal.signoff.reject', 'Reject'), icon: 'fa-circle-xmark' }
                                        ].map((opt) => `
                                            <label class="cp-decision-radio ${draft.decision === opt.val ? 'is-checked' : ''}">
                                                <input type="radio" name="cpDecision_${esc(cid)}" value="${esc(opt.val)}"
                                                    data-cp-signoff-decision="${esc(cid)}"
                                                    ${draft.decision === opt.val ? 'checked' : ''} />
                                                <i class="fa-solid ${esc(opt.icon)}" aria-hidden="true"></i>
                                                <span>${esc(opt.label)}</span>
                                            </label>
                                        `).join('')}
                                    </div>
                                    <div>
                                        <textarea class="cp-textarea" rows="3" maxlength="${MAX_SIGNOFF_NOTES_CHARS}"
                                            data-cp-signoff-notes="${esc(cid)}"
                                            placeholder="${esc(t('portal.signoff.notesPlaceholder', 'Optional sign-off remarks or conditions (max 2,000 characters)...'))}">${esc(draft.notes)}</textarea>
                                        <div class="cp-char-counter ${notesLen > MAX_SIGNOFF_NOTES_CHARS ? 'is-over' : ''}" data-cp-signoff-counter="${esc(cid)}">
                                            ${esc(t('common.charsCount', { count: notesLen, max: MAX_SIGNOFF_NOTES_CHARS }, `${notesLen} / ${MAX_SIGNOFF_NOTES_CHARS} characters`))}
                                        </div>
                                    </div>
                                    <div style="display:flex;justify-content:flex-end;">
                                        <button type="submit" class="btn btn-primary btn-sm" ${draft.submitting || notesLen > MAX_SIGNOFF_NOTES_CHARS ? 'disabled' : ''}>
                                            <i class="fa-solid ${draft.submitting ? 'fa-spinner fa-spin' : 'fa-signature'}" aria-hidden="true"></i>
                                            ${esc(t('portal.signoff.submit', 'Submit Client Sign-Off'))}
                                        </button>
                                    </div>
                                </form>
                            ` : `
                                <div class="placeholder-item" style="font-size:0.82rem;">
                                    <i class="fa-regular fa-clock" aria-hidden="true"></i>
                                    ${esc(t('portal.signoff.notReady', 'Waiting for internal QC sign-off readiness.'))}
                                </div>
                            `}
                        </div>
                    `;
                }).join('')}
            </div>
        `}
    `;
}

function renderMain() {
    if (!hostContainer) return;

    const notesCount = getReleaseNotesEntries().length;
    const cyclesCount = getUatCyclesFromSummary().length;

    let bodyHtml = '';
    if (state.activeSection === 'overview') bodyHtml = renderOverviewSectionHtml();
    else if (state.activeSection === 'docs') bodyHtml = renderDocsSectionHtml();
    else if (state.activeSection === 'notes') bodyHtml = renderReleaseNotesSectionHtml();
    else bodyHtml = renderSignoffSectionHtml();

    hostContainer.innerHTML = `
        <div class="cp-shell">
            <div class="view-header cp-header">
                <div>
                    <h2><i class="fa-solid fa-building-user" aria-hidden="true" style="color:var(--brand);"></i> ${esc(t('portal.title', 'Client & Executive Portal'))}</h2>
                    <p class="description-text">${esc(t('portal.subtitle', 'Approved deliverables, release progress, client summaries, downloadable release packs, and UAT sign-off.'))}</p>
                </div>
                <div class="cp-header-controls">
                    <span class="cp-pill">${esc(t('common.project', 'Project'))}: <strong>${esc(state.projectId)}</strong></span>
                    ${renderLocaleSwitcherHtml({ id: 'cpLocaleSelect', current: getLocale() })}
                    <button type="button" class="btn btn-secondary btn-sm" data-cp-action="refresh" ${state.loadingSummary ? 'disabled' : ''}>
                        <i class="fa-solid ${state.loadingSummary ? 'fa-spinner fa-spin' : 'fa-rotate'}" aria-hidden="true"></i>
                        ${esc(t('common.refresh', 'Refresh'))}
                    </button>
                </div>
            </div>

            <nav class="cp-nav-pills" aria-label="Client Portal Sections">
                <button type="button" class="cp-nav-btn ${state.activeSection === 'overview' ? 'is-active' : ''}" data-cp-action="switch-section" data-section="overview">
                    <i class="fa-solid fa-heart-pulse" aria-hidden="true"></i>
                    ${esc(t('portal.nav.overview', 'Release Health & UAT'))}
                </button>
                <button type="button" class="cp-nav-btn ${state.activeSection === 'docs' ? 'is-active' : ''}" data-cp-action="switch-section" data-section="docs">
                    <i class="fa-solid fa-file-circle-check" aria-hidden="true"></i>
                    ${esc(t('portal.nav.docs', 'Approved Documents'))} (${esc(state.approvedDocs.length)})
                </button>
                <button type="button" class="cp-nav-btn ${state.activeSection === 'notes' ? 'is-active' : ''}" data-cp-action="switch-section" data-section="notes">
                    <i class="fa-solid fa-scroll" aria-hidden="true"></i>
                    ${esc(t('portal.nav.notes', 'Release Notes'))} (${esc(notesCount)})
                </button>
                <button type="button" class="cp-nav-btn ${state.activeSection === 'signoff' ? 'is-active' : ''}" data-cp-action="switch-section" data-section="signoff">
                    <i class="fa-solid fa-clipboard-check" aria-hidden="true"></i>
                    ${esc(t('portal.nav.signoff', 'UAT Sign-Off'))} (${esc(cyclesCount)})
                </button>
            </nav>

            ${state.summaryError ? `<div class="cp-alert-err">${esc(state.summaryError)}</div>` : ''}
            ${state.loadingSummary && !state.summary ? `<div class="card"><div class="loader"><i class="fa-solid fa-spinner fa-spin"></i> ${esc(t('common.loading', 'Loading...'))}</div></div>` : bodyHtml}
        </div>
    `;

    if (state.activeSection === 'overview' && !state.loadingSummary) {
        mountPortalFeedbackWidget();
    }
}

// =========================================================================
// Event Binding & Lifecycle
// =========================================================================

function bindEvents(container) {
    if (!container || container.dataset.cpBound === 'true') return;
    container.dataset.cpBound = 'true';

    container.addEventListener('change', (e) => {
        if (e.target.matches('[data-pb-locale-select]')) {
            setLocale(e.target.value);
            return;
        }
        const cid = e.target.getAttribute('data-cp-signoff-decision');
        if (cid) {
            const cycles = getUatCyclesFromSummary();
            const cycle = cycles.find(c => String(c.id || c.cycle_id) === cid) || { id: cid };
            const draft = getCycleDraft(cycle);
            draft.decision = e.target.value;
            renderMain();
        }
    });

    container.addEventListener('input', (e) => {
        if (e.target.id === 'cpDocSearchInput') {
            state.docSearch = e.target.value;
            renderMain();
            const nextInput = container.querySelector('#cpDocSearchInput');
            if (nextInput) {
                nextInput.focus();
                nextInput.setSelectionRange(nextInput.value.length, nextInput.value.length);
            }
            return;
        }
        if (e.target.id === 'cpCommentBody') {
            state.commentDraft = e.target.value;
            const counter = container.querySelector('#cpCommentCounter');
            if (counter) {
                const len = state.commentDraft.length;
                counter.textContent = t('common.charsCount', { count: len, max: MAX_COMMENT_CHARS }, `${len} / ${MAX_COMMENT_CHARS} characters`);
                counter.classList.toggle('is-over', len > MAX_COMMENT_CHARS);
            }
            return;
        }
        const cid = e.target.getAttribute('data-cp-signoff-notes');
        if (cid) {
            const cycles = getUatCyclesFromSummary();
            const cycle = cycles.find(c => String(c.id || c.cycle_id) === cid) || { id: cid };
            const draft = getCycleDraft(cycle);
            draft.notes = e.target.value;
            const counter = Array.from(container.querySelectorAll('[data-cp-signoff-counter]'))
                .find(el => el.getAttribute('data-cp-signoff-counter') === cid);
            if (counter) {
                const len = draft.notes.length;
                counter.textContent = t('common.charsCount', { count: len, max: MAX_SIGNOFF_NOTES_CHARS }, `${len} / ${MAX_SIGNOFF_NOTES_CHARS} characters`);
                counter.classList.toggle('is-over', len > MAX_SIGNOFF_NOTES_CHARS);
            }
        }
    });

    container.addEventListener('submit', async (e) => {
        if (e.target.id === 'cpCommentForm') {
            e.preventDefault();
            await postClientComment();
        } else if (e.target.classList.contains('cp-signoff-form')) {
            e.preventDefault();
            const cid = e.target.getAttribute('data-cycle-id');
            const cycle = getUatCyclesFromSummary().find(c => String(c.id || c.cycle_id) === cid);
            if (cycle) {
                await submitClientSignoff(cycle);
            }
        }
    });

    container.addEventListener('click', async (e) => {
        const btn = e.target?.closest?.('[data-cp-action]');
        if (!btn || !container.contains(btn)) return;
        const action = btn.getAttribute('data-cp-action');

        if (action === 'switch-section') {
            state.activeSection = btn.getAttribute('data-section') || 'overview';
            renderMain();
        } else if (action === 'refresh') {
            await Promise.allSettled([loadPortalSummary(), loadApprovedDocuments()]);
        } else if (action === 'download-pack') {
            await downloadReleasePack();
        } else if (action === 'select-doc') {
            const key = btn.getAttribute('data-doc-key');
            const doc = state.approvedDocs.find(d => d.doc_key === key);
            if (doc) await selectDocument(doc);
        } else if (action === 'download-doc') {
            const fmt = btn.getAttribute('data-format') || 'md';
            await downloadDocumentFormat(fmt);
        }
    });
}

async function onActivate(payload = {}) {
    injectStyles();
    if (payload.container && !hostContainer) {
        hostContainer = payload.container;
        bindEvents(hostContainer);
    } else if (!hostContainer) {
        hostContainer = document.getElementById('clientPortalTab');
        if (hostContainer) bindEvents(hostContainer);
    }

    const ctx = payload.context || PBWorkbench.getContext();
    const nextProj = ctx.projectId || 'default';
    const ctxChanged = state.projectId !== nextProj;
    state.projectId = nextProj;

    const searchParams = payload.searchParams || (typeof window !== 'undefined' ? new URLSearchParams(window.location.search) : new URLSearchParams());
    const sec = searchParams.get('section') || searchParams.get('view');
    if (sec && ['overview', 'docs', 'notes', 'signoff'].includes(sec)) {
        state.activeSection = sec;
    }

    if (ctxChanged || contextDirty || !state.summary) {
        contextDirty = false;
        renderMain();
        await loadPortalSummary();
        await loadApprovedDocuments();
    } else {
        renderMain();
    }
}

export async function init({ container } = {}) {
    if (!initialized) {
        initialized = true;
        injectStyles();
        hostContainer = container || (typeof document !== 'undefined' ? document.getElementById('clientPortalTab') : null);
        if (hostContainer) {
            bindEvents(hostContainer);
        }
    }
}

PBWorkbench.registerTabHooks('clientPortalTab', onActivate);

PBWorkbench.subscribeContext((nextCtx) => {
    const nextProj = nextCtx?.projectId || 'default';
    if (nextProj === state.projectId) return;
    state.projectId = nextProj;
    state.summary = null;
    state.approvedDocs = [];
    state.selectedDocKey = '';
    state.docContentMd = '';
    state.comments = [];
    state.signoffDrafts.clear();
    contextDirty = true;

    const tabEl = hostContainer || (typeof document !== 'undefined' ? document.getElementById('clientPortalTab') : null);
    if (tabEl && tabEl.classList.contains('active')) {
        contextDirty = false;
        loadPortalSummary().then(() => loadApprovedDocuments());
    }
});

PBWorkbench.subscribeAccount(() => {
    const tabEl = hostContainer || (typeof document !== 'undefined' ? document.getElementById('clientPortalTab') : null);
    if (tabEl && tabEl.classList.contains('active')) {
        renderMain();
    }
});

subscribeLocale(() => {
    const tabEl = hostContainer || (typeof document !== 'undefined' ? document.getElementById('clientPortalTab') : null);
    if (tabEl && tabEl.classList.contains('active')) {
        renderMain();
    }
});

export { onActivate };
export default { init, onActivate };
