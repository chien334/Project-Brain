/**
 * ProjectBrain v3.1 — AI Feedback & Self-Learning Hub (`learning_hub.js`)
 *
 * Implements `/app/learning` (`learningHubTab`) for M8 (`AC-LEARN-01..05`)
 * and M8 v2 Hindsight-Inspired Self-Learning (`AC-M8V2-23`):
 * 1. Review Queue (`pending_review` & `needs_revalidation`):
 *    - Side-by-side comparison cards (`AI trả lời sai` vs `Góp ý sửa của @user` +
 *      `rationale` + `responsible_owner` + contributor persona badge).
 *    - Live Conflict Check (`dry_run=true`) highlighting conflicting `LR-xxx` rules.
 *    - Explicit `visibility` override selector (`internal` vs `client_visible`).
 *    - Approve / Approve & Supersede / Request Info / Reject actions
 *      (`POST /learning/feedback/{id}/review`, gated by `learning:approve`).
 * 2. Machine-Proposed Lessons (`proposed` — internal only):
 *    - Pending `LR-n` rules proposed by `@system_learner` (`GET /learning/rules?status=pending`).
 *    - Live Conflict Check (`dry_run=true`) and 1-click Approve / Reject wired to
 *      the existing 2-person `POST /learning/feedback/{id}/review` gate.
 * 3. Mistake Observations (`observations` — internal only):
 *    - Consolidated beliefs (`GET /learning/observations?include_history=true`) with
 *      `proof_count`, status/severity filters, expandable evolution history drawer,
 *      and manual "Consolidate Now" trigger (`POST /learning/consolidate`).
 * 4. Living Project Pitfalls Page (`pitfalls`):
 *    - Zero-LLM preview (`GET /learning/pitfalls-page`) rendered via vendored
 *      `DOMPurify.sanitize(...)` + `esc(...)` with version badge, visibility pill,
 *      and `based_on_observation_ids` chips (portal clients see `client_visible` only).
 * 5. Learned Rules Registry:
 *    - Filterable list (`active`, `needs_revalidation`, `superseded`, `revoked`, `all`)
 *      via `GET /learning/rules`.
 * 6. Accountability & Attribution Ledger ("Ai góp ý & Chịu trách nhiệm?" — internal only):
 *    - Filterable by `username`, `responsible_owner`, `doc_key`, `req_code`, `rule_code`
 *      calling `GET /learning/attribution`.
 */

import { PBWorkbench } from './workbench_bridge.js';
import { openFeedbackModal, openRuleLineagePopover } from './feedback_widget.js';

const STYLE_ID = 'pb-learning-hub-styles';
const REVOKE_DIALOG_ID = 'pbLearningRevokeDialog';
const VALID_SUBTABS = new Set(['queue', 'proposed', 'observations', 'pitfalls', 'rules', 'ledger']);
const INTERNAL_ONLY_SUBTABS = new Set(['ledger', 'proposed', 'observations']);

const esc = (v) => PBWorkbench.escapeHTML(v);

function renderSafeSanitizedMarkdown(mdText) {
    const raw = String(mdText ?? '');
    if (!raw.trim()) return '';
    const rendered = PBWorkbench.renderSafeMarkdown(raw);
    if (PBWorkbench.DOMPurify && typeof PBWorkbench.DOMPurify.sanitize === 'function') {
        return PBWorkbench.DOMPurify.sanitize(rendered);
    }
    return esc(raw);
}

let hostContainer = null;
let initialized = false;
let contextDirty = false;
let activeFetchSeq = 0;

const state = {
    projectId: 'default',
    sourceId: '',
    branch: 'main',
    activeSubTab: 'queue', // queue | proposed | observations | pitfalls | rules | ledger
    queueFilters: {
        status: 'pending_review', // pending_review | needs_info | all | approved_learned | rejected
        feedbackType: '',
        docKey: '',
        submittedBy: '',
        responsibleOwner: ''
    },
    rulesFilters: {
        status: 'active', // active | needs_revalidation | superseded | revoked | all
        q: '',
        docKey: '',
        contributedBy: '',
        responsibleOwner: ''
    },
    ledgerFilters: {
        username: '',
        responsibleOwner: '',
        docKey: '',
        reqCode: '',
        ruleCode: ''
    },
    observationFilters: {
        status: 'active', // active | superseded | ended | all
        severity: '',
        subject: ''
    },
    feedbackItems: [],
    revalidationRules: [],
    proposedRules: [],
    proposedFeedbackMap: new Map(),
    proposedProofCountMap: new Map(),
    observations: [],
    expandedObservationIds: new Set(),
    pitfallsPage: null,
    consolidating: false,
    lastConsolidationSummary: null,
    rules: [],
    ledgerRows: [],
    // Map<feedbackId, { loading, conflicts, checkedAt, selectedSupersedeIds, error, selfBlocked }>
    conflictPreviews: new Map(),
    // Map<feedbackId, { triggerPattern, verifiedCorrection, scopeType, targetDocKey, targetPersona, responsibleOwner, visibility, reviewNotes }>
    reviewDrafts: new Map(),
    loading: false,
    error: ''
};

function ensureStyles() {
    if (typeof document === 'undefined') return;
    if (document.getElementById(STYLE_ID)) return;
    const style = document.createElement('style');
    style.id = STYLE_ID;
    style.textContent = `
        .lh-shell {
            display: flex;
            flex-direction: column;
            gap: 1rem;
        }
        .lh-kpi-strip {
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
            gap: 0.75rem;
        }
        .lh-kpi-card {
            padding: 0.75rem 0.9rem;
            border-radius: var(--radius-md, 10px);
            background: var(--bg-surface, #ffffff);
            border: 1px solid var(--border-subtle, #d5dfe8);
            display: flex;
            flex-direction: column;
            gap: 0.2rem;
        }
        .lh-kpi-label {
            font-size: 0.75rem;
            color: var(--text-muted, #475569);
            font-weight: 600;
        }
        .lh-kpi-value {
            font-size: 1.35rem;
            font-weight: 700;
            font-family: var(--font-mono, monospace);
            color: var(--text-primary, #0f172a);
        }
        .lh-filter-bar {
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(160px, 1fr));
            gap: 0.6rem;
            align-items: end;
            padding: 0.8rem;
            border-radius: var(--radius-md, 10px);
            background: var(--bg-surface, #ffffff);
            border: 1px solid var(--border-subtle, #d5dfe8);
        }
        .lh-filter-actions {
            display: flex;
            align-items: center;
            gap: 0.45rem;
            flex-wrap: wrap;
        }
        .lh-queue-list,
        .lh-rules-list {
            display: flex;
            flex-direction: column;
            gap: 0.9rem;
        }
        .lh-review-card,
        .lh-rule-card {
            display: flex;
            flex-direction: column;
            gap: 0.75rem;
            padding: 1rem;
            border-radius: var(--radius-md, 10px);
            background: var(--bg-surface, #ffffff);
            border: 1px solid var(--border-subtle, #d5dfe8);
            box-shadow: var(--shadow-card);
        }
        .lh-card-head {
            display: flex;
            align-items: flex-start;
            justify-content: space-between;
            gap: 0.75rem;
            flex-wrap: wrap;
            padding-bottom: 0.55rem;
            border-bottom: 1px solid var(--border-subtle, #d5dfe8);
        }
        .lh-badge-row {
            display: flex;
            align-items: center;
            gap: 0.35rem;
            flex-wrap: wrap;
        }
        .lh-compare-grid {
            display: grid;
            grid-template-columns: repeat(2, minmax(0, 1fr));
            gap: 0.8rem;
        }
        .lh-compare-pane {
            padding: 0.75rem;
            border-radius: var(--radius-sm, 6px);
            border: 1px solid var(--border-subtle, #d5dfe8);
            background: var(--bg-canvas, #f4f7f9);
            display: flex;
            flex-direction: column;
            gap: 0.4rem;
        }
        .lh-compare-pane.is-wrong {
            border-left: 3px solid var(--danger, #dc2626);
        }
        .lh-compare-pane.is-correction {
            border-left: 3px solid var(--success, #059669);
        }
        .lh-pane-title {
            font-size: 0.76rem;
            font-weight: 700;
            text-transform: uppercase;
            letter-spacing: 0.03em;
            color: var(--text-muted, #475569);
        }
        .lh-pane-body {
            font-size: 0.85rem;
            line-height: 1.5;
            white-space: pre-wrap;
            word-break: break-word;
            max-height: 220px;
            overflow-y: auto;
        }
        .lh-rationale-box {
            padding: 0.5rem 0.7rem;
            border-radius: var(--radius-sm, 6px);
            background: var(--bg-elevated, #edf2f7);
            font-size: 0.81rem;
            color: var(--text-primary, #0f172a);
        }
        .lh-conflict-box {
            padding: 0.7rem 0.85rem;
            border-radius: var(--radius-sm, 6px);
            border: 1px solid color-mix(in oklab, var(--amber, #b45309) 45%, transparent);
            background: var(--amber-tint, rgba(180, 83, 9, 0.12));
            display: flex;
            flex-direction: column;
            gap: 0.5rem;
        }
        .lh-conflict-box.is-clean {
            border-color: color-mix(in oklab, var(--success, #059669) 40%, transparent);
            background: var(--success-tint, rgba(5, 150, 105, 0.12));
        }
        .lh-conflict-item {
            padding: 0.5rem 0.65rem;
            border-radius: var(--radius-sm, 6px);
            background: var(--bg-surface, #ffffff);
            border: 1px solid var(--border-subtle, #d5dfe8);
            display: flex;
            flex-direction: column;
            gap: 0.25rem;
            font-size: 0.8rem;
        }
        .lh-review-fields {
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(190px, 1fr));
            gap: 0.6rem;
        }
        .lh-review-actions {
            display: flex;
            align-items: center;
            justify-content: space-between;
            gap: 0.5rem;
            flex-wrap: wrap;
            padding-top: 0.55rem;
            border-top: 1px solid var(--border-subtle, #d5dfe8);
        }
        .lh-effect-wrap {
            display: flex;
            flex-direction: column;
            gap: 0.3rem;
            min-width: 220px;
        }
        .lh-effect-bar {
            height: 8px;
            border-radius: 999px;
            background: var(--bg-elevated, #edf2f7);
            overflow: hidden;
            display: flex;
        }
        .lh-effect-pos {
            background: var(--success, #059669);
            height: 100%;
        }
        .lh-effect-neg {
            background: var(--danger, #dc2626);
            height: 100%;
        }
        .lh-effect-stats {
            display: flex;
            align-items: center;
            gap: 0.6rem;
            font-size: 0.76rem;
            color: var(--text-muted, #475569);
            font-family: var(--font-mono, monospace);
        }
        .lh-timeline {
            display: flex;
            align-items: center;
            gap: 0.3rem;
            flex-wrap: wrap;
        }
        .lh-timeline-node {
            font-family: var(--font-mono, monospace);
            font-size: 0.74rem;
            padding: 0.14rem 0.45rem;
            border-radius: 999px;
            border: 1px solid var(--border-strong, #b8c7d6);
            background: var(--bg-elevated, #edf2f7);
            cursor: pointer;
        }
        .lh-timeline-node.is-current {
            border-color: var(--brand, #0f766e);
            background: var(--brand-tint, rgba(15, 118, 110, 0.11));
            color: var(--brand, #0f766e);
            font-weight: 700;
        }
        .lh-section-title {
            font-size: 0.95rem;
            font-weight: 700;
            display: flex;
            align-items: center;
            gap: 0.45rem;
            margin-bottom: 0.4rem;
        }
        .lh-self-notice {
            padding: 0.45rem 0.7rem;
            border-radius: var(--radius-sm, 6px);
            background: var(--info-tint, rgba(2, 132, 199, 0.12));
            color: var(--text-primary, #0f172a);
            font-size: 0.8rem;
        }
        .lh-obs-list {
            display: flex;
            flex-direction: column;
            gap: 0.85rem;
        }
        .lh-obs-card,
        .lh-pitfalls-card {
            display: flex;
            flex-direction: column;
            gap: 0.7rem;
            padding: 1rem;
            border-radius: var(--radius-md, 10px);
            background: var(--bg-surface, #ffffff);
            border: 1px solid var(--border-subtle, #d5dfe8);
            box-shadow: var(--shadow-card);
        }
        .lh-obs-statement {
            font-size: 0.9rem;
            line-height: 1.5;
            color: var(--text-primary, #0f172a);
            white-space: pre-wrap;
            word-break: break-word;
        }
        .lh-history-drawer {
            margin-top: 0.25rem;
            padding: 0.7rem 0.85rem;
            border-radius: var(--radius-sm, 6px);
            background: var(--bg-canvas, #f4f7f9);
            border: 1px solid var(--border-subtle, #d5dfe8);
            display: flex;
            flex-direction: column;
            gap: 0.5rem;
        }
        .lh-history-item {
            padding: 0.5rem 0.65rem;
            border-radius: var(--radius-sm, 6px);
            background: var(--bg-surface, #ffffff);
            border-left: 3px solid var(--brand, #0f766e);
            font-size: 0.8rem;
            display: flex;
            flex-direction: column;
            gap: 0.25rem;
        }
        .lh-pitfalls-meta {
            display: flex;
            align-items: center;
            justify-content: space-between;
            gap: 0.75rem;
            flex-wrap: wrap;
            padding-bottom: 0.6rem;
            border-bottom: 1px solid var(--border-subtle, #d5dfe8);
        }
        .lh-chip-list {
            display: flex;
            align-items: center;
            gap: 0.35rem;
            flex-wrap: wrap;
        }
        .lh-chip {
            font-family: var(--font-mono, monospace);
            font-size: 0.74rem;
            padding: 0.14rem 0.45rem;
            border-radius: 999px;
            background: var(--bg-elevated, #edf2f7);
            border: 1px solid var(--border-subtle, #d5dfe8);
            color: var(--text-primary, #0f172a);
        }
        .lh-pitfalls-body {
            padding: 0.85rem 1rem;
            border-radius: var(--radius-sm, 6px);
            background: var(--bg-canvas, #f4f7f9);
            border: 1px solid var(--border-subtle, #d5dfe8);
            font-size: 0.88rem;
            line-height: 1.55;
            word-break: break-word;
        }
        .lh-consolidate-banner {
            padding: 0.6rem 0.85rem;
            border-radius: var(--radius-sm, 6px);
            background: var(--success-tint, rgba(5, 150, 105, 0.12));
            border: 1px solid color-mix(in oklab, var(--success, #059669) 35%, transparent);
            font-size: 0.82rem;
            display: flex;
            align-items: center;
            justify-content: space-between;
            gap: 0.5rem;
            flex-wrap: wrap;
        }
        .pb-attr-badge {
            display: inline-flex;
            align-items: center;
            gap: 0.3rem;
            padding: 0.22rem 0.55rem;
            border-radius: 999px;
            border: 1px solid color-mix(in oklab, var(--brand, #0f766e) 38%, transparent);
            background: var(--brand-tint, rgba(15, 118, 110, 0.11));
            color: var(--text-primary, #0f172a);
            font-size: 0.74rem;
            line-height: 1.3;
            cursor: pointer;
            transition: background var(--transition, 160ms ease), border-color var(--transition, 160ms ease);
        }
        .pb-attr-badge:hover {
            border-color: var(--brand, #0f766e);
            background: color-mix(in oklab, var(--brand, #0f766e) 18%, transparent);
        }
        .pb-attr-badge-code {
            font-family: var(--font-mono, monospace);
            font-weight: 700;
            color: var(--brand, #0f766e);
        }
        .pb-fw-meta-hint {
            font-size: 0.73rem;
            color: var(--text-muted, #475569);
        }
        @media (max-width: 900px) {
            .lh-compare-grid {
                grid-template-columns: 1fr;
            }
        }
    `;
    document.head.appendChild(style);
}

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

function extractList(data, keys) {
    if (Array.isArray(data)) return data;
    if (data && typeof data === 'object') {
        for (const k of keys) {
            if (Array.isArray(data[k])) return data[k];
        }
    }
    return [];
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

function statusTone(status) {
    const st = String(status || '').toLowerCase();
    if (st === 'active' || st === 'approved_learned') return 'success';
    if (st === 'pending' || st === 'pending_review' || st === 'needs_revalidation' || st === 'needs_info') return 'warning';
    if (st === 'revoked' || st === 'rejected' || st === 'ended') return 'danger';
    return 'muted';
}

function severityTone(sev) {
    const s = String(sev || 'medium').toLowerCase();
    if (s === 'critical' || s === 'high') return 'danger';
    if (s === 'medium') return 'warning';
    return 'muted';
}

function personaLabel(persona) {
    const p = String(persona || 'developer').trim().toLowerCase();
    const map = {
        ba: 'BA',
        pm: 'PM',
        qc: 'QC',
        developer: 'DEV',
        tech_lead: 'TECH_LEAD',
        client: 'CLIENT'
    };
    return map[p] || p.toUpperCase();
}

function getReviewDraft(fb) {
    if (!state.reviewDrafts.has(fb.id)) {
        const explicitOwner = String(fb.responsible_owner || '').trim();
        const submitter = String(fb.submitted_by_username || '').trim();
        const reviewerUsername = String(PBWorkbench.getAccount()?.username || '').trim();
        const defaultOwner = explicitOwner
            || (submitter === 'system_learner' ? reviewerUsername : submitter);
        state.reviewDrafts.set(fb.id, {
            triggerPattern: String(fb.query_text || '').trim().slice(0, 300),
            verifiedCorrection: String(fb.user_correction_text || ''),
            scopeType: 'project',
            targetDocKey: String(fb.doc_key || ''),
            targetPersona: '',
            responsibleOwner: defaultOwner,
            visibility: String(fb.visibility || 'internal') === 'client_visible' ? 'client_visible' : 'internal',
            reviewNotes: ''
        });
    }
    return state.reviewDrafts.get(fb.id);
}

function getConflictState(fbId) {
    if (!state.conflictPreviews.has(fbId)) {
        state.conflictPreviews.set(fbId, {
            loading: false,
            conflicts: null,
            selectedSupersedeIds: new Set(),
            error: '',
            selfBlocked: false
        });
    }
    return state.conflictPreviews.get(fbId);
}

function findFeedbackForReview(feedbackId) {
    if (!feedbackId) return null;
    const direct = state.feedbackItems.find(item => item.id === feedbackId);
    if (direct) return direct;
    if (state.proposedFeedbackMap.has(feedbackId)) {
        return state.proposedFeedbackMap.get(feedbackId);
    }
    const proposedRule = state.proposedRules.find(r => r.feedback_id === feedbackId);
    if (proposedRule) {
        return {
            id: proposedRule.feedback_id,
            submitted_by_username: proposedRule.contributed_by_username || 'system_learner',
            submitted_by_persona: proposedRule.contributed_by_persona || 'system',
            query_text: proposedRule.trigger_pattern || '',
            user_correction_text: proposedRule.verified_correction || '',
            doc_key: proposedRule.target_doc_key || '',
            responsible_owner: proposedRule.responsible_owner || '',
            visibility: proposedRule.visibility || 'internal',
            status: 'pending_review'
        };
    }
    return null;
}

async function triggerManualConsolidation() {
    if (PBWorkbench.isPortalOnly() || !can('learning:approve') || state.consolidating) {
        return;
    }
    state.consolidating = true;
    renderMainView();
    try {
        const res = await PBWorkbench.apiJson('/learning/consolidate', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                project_id: state.projectId || 'default',
                branch: state.branch || 'main',
                source_id: '__shared__',
                use_llm: true
            })
        });
        state.lastConsolidationSummary = res || null;
        const processed = Number(res?.processed || 0);
        const proposed = Array.isArray(res?.proposed_rules)
            ? res.proposed_rules.length
            : Number(res?.proposed_rules || 0);
        const mode = String(res?.mode || 'deterministic_fallback');
        PBWorkbench.showToast(
            `Đã tổng hợp ${processed} mistake episodes (${mode}); đề xuất ${proposed} quy tắc mới; pitfalls v${res?.page_version ?? 0}.`,
            'success',
            4500
        );
        await loadSubTabData();
    } catch (err) {
        PBWorkbench.showToast(
            err?.message || 'Không thể chạy tổng hợp mistake consolidation.',
            err?.status === 403 ? 'warning' : 'error'
        );
    } finally {
        state.consolidating = false;
        renderMainView();
    }
}

async function loadSubTabData() {
    const seq = ++activeFetchSeq;
    const isPortalOnly = PBWorkbench.isPortalOnly();

    if (isPortalOnly && INTERNAL_ONLY_SUBTABS.has(state.activeSubTab)) {
        state.activeSubTab = 'rules';
    }

    state.loading = true;
    state.error = '';
    renderMainView();

    const proj = state.projectId || 'default';

    try {
        if (state.activeSubTab === 'queue') {
            const fbParams = new URLSearchParams({ project_id: proj });
            if (state.queueFilters.status && state.queueFilters.status !== 'all') {
                fbParams.set('status', state.queueFilters.status);
            }
            if (state.queueFilters.feedbackType) fbParams.set('feedback_type', state.queueFilters.feedbackType);
            if (state.queueFilters.docKey) fbParams.set('doc_key', state.queueFilters.docKey);
            if (state.queueFilters.submittedBy) fbParams.set('submitted_by', state.queueFilters.submittedBy);
            if (state.queueFilters.responsibleOwner) fbParams.set('responsible_owner', state.queueFilters.responsibleOwner);

            const revalParams = new URLSearchParams({
                project_id: proj,
                status: 'needs_revalidation'
            });

            const [fbRes, revalRes] = await Promise.allSettled([
                PBWorkbench.apiJson(`/learning/feedback?${fbParams.toString()}`),
                isPortalOnly
                    ? Promise.resolve({ rules: [] })
                    : PBWorkbench.apiJson(`/learning/rules?${revalParams.toString()}`)
            ]);
            if (seq !== activeFetchSeq) return;

            if (fbRes.status === 'fulfilled') {
                state.feedbackItems = extractList(fbRes.value, ['feedback', 'items', 'records', 'data']);
            } else {
                state.error = fbRes.reason?.message || 'Không thể tải hàng đợi góp ý.';
            }
            if (revalRes.status === 'fulfilled') {
                state.revalidationRules = extractList(revalRes.value, ['rules', 'items', 'data']);
            }
        } else if (state.activeSubTab === 'proposed') {
            const pendingRulesParams = new URLSearchParams({
                project_id: proj,
                status: 'pending'
            });
            const pendingFbParams = new URLSearchParams({
                project_id: proj,
                status: 'pending_review'
            });
            const needsInfoFbParams = new URLSearchParams({
                project_id: proj,
                status: 'needs_info'
            });
            const obsParams = new URLSearchParams({
                project_id: proj,
                status: 'active',
                branch: state.branch || 'main'
            });

            const [rulesRes, fbRes, needsInfoFbRes, obsRes] = await Promise.allSettled([
                PBWorkbench.apiJson(`/learning/rules?${pendingRulesParams.toString()}`),
                PBWorkbench.apiJson(`/learning/feedback?${pendingFbParams.toString()}`),
                PBWorkbench.apiJson(`/learning/feedback?${needsInfoFbParams.toString()}`),
                PBWorkbench.apiJson(`/learning/observations?${obsParams.toString()}`)
            ]);
            if (seq !== activeFetchSeq) return;

            if (rulesRes.status === 'fulfilled') {
                state.proposedRules = extractList(rulesRes.value, ['rules', 'items', 'data']);
            } else {
                state.error = rulesRes.reason?.message || 'Không thể tải danh sách Machine-Proposed Lessons.';
            }

            state.proposedFeedbackMap.clear();
            for (const res of [fbRes, needsInfoFbRes]) {
                if (res.status === 'fulfilled') {
                    const fbList = extractList(res.value, ['feedback', 'items', 'records', 'data']);
                    fbList.forEach((fb) => {
                        if (fb && fb.id) state.proposedFeedbackMap.set(fb.id, fb);
                    });
                }
            }

            state.proposedProofCountMap.clear();
            if (obsRes.status === 'fulfilled') {
                const obsList = extractList(obsRes.value, ['observations', 'items', 'data']);
                obsList.forEach((obs) => {
                    if (obs && obs.proposed_rule_id) {
                        state.proposedProofCountMap.set(obs.proposed_rule_id, Number(obs.proof_count || 1));
                    }
                });
            }
        } else if (state.activeSubTab === 'observations') {
            const params = new URLSearchParams({
                project_id: proj,
                include_history: 'true',
                branch: state.branch || 'main'
            });
            if (state.observationFilters.status && state.observationFilters.status !== 'all') {
                params.set('status', state.observationFilters.status);
            }
            if (state.observationFilters.severity) {
                params.set('severity', state.observationFilters.severity);
            }
            if (state.observationFilters.subject) {
                params.set('subject', state.observationFilters.subject);
            }

            const data = await PBWorkbench.apiJson(`/learning/observations?${params.toString()}`);
            if (seq !== activeFetchSeq) return;
            state.observations = extractList(data, ['observations', 'items', 'data']);
        } else if (state.activeSubTab === 'pitfalls') {
            const params = new URLSearchParams({
                project_id: proj,
                source_id: '__shared__',
                branch: state.branch || 'main',
                slug: 'pitfalls'
            });
            const data = await PBWorkbench.apiJson(`/learning/pitfalls-page?${params.toString()}`);
            if (seq !== activeFetchSeq) return;
            state.pitfallsPage = (data && typeof data === 'object' && data.page && typeof data.page === 'object')
                ? data.page
                : (data || null);
        } else if (state.activeSubTab === 'rules') {
            const params = new URLSearchParams({
                project_id: proj,
                status: isPortalOnly ? 'active' : (state.rulesFilters.status || 'active')
            });
            if (state.rulesFilters.q) params.set('q', state.rulesFilters.q);
            if (state.rulesFilters.docKey) params.set('doc_key', state.rulesFilters.docKey);
            if (state.rulesFilters.contributedBy) params.set('contributed_by', state.rulesFilters.contributedBy);
            if (state.rulesFilters.responsibleOwner) params.set('responsible_owner', state.rulesFilters.responsibleOwner);

            const data = await PBWorkbench.apiJson(`/learning/rules?${params.toString()}`);
            if (seq !== activeFetchSeq) return;
            state.rules = extractList(data, ['rules', 'items', 'data']);
        } else if (state.activeSubTab === 'ledger') {
            const params = new URLSearchParams({
                project_id: proj,
                format: 'json'
            });
            if (state.ledgerFilters.username) params.set('username', state.ledgerFilters.username);
            if (state.ledgerFilters.docKey) params.set('doc_key', state.ledgerFilters.docKey);
            if (state.ledgerFilters.reqCode) params.set('req_code', state.ledgerFilters.reqCode);
            if (state.ledgerFilters.ruleCode) params.set('rule_code', state.ledgerFilters.ruleCode);

            const data = await PBWorkbench.apiJson(`/learning/attribution?${params.toString()}`);
            if (seq !== activeFetchSeq) return;
            let rows = extractList(data, ['attribution', 'ledger', 'rows', 'items', 'data']);
            const ownerFilter = state.ledgerFilters.responsibleOwner.trim().toLowerCase();
            if (ownerFilter) {
                rows = rows.filter(r =>
                    String(r.responsible_owner || '').trim().toLowerCase().includes(ownerFilter)
                );
            }
            state.ledgerRows = rows;
        }
    } catch (err) {
        if (seq !== activeFetchSeq) return;
        state.error = err?.message || 'Không thể tải dữ liệu AI Learning Hub.';
    } finally {
        if (seq === activeFetchSeq) {
            state.loading = false;
            renderMainView();
        }
    }
}

async function runConflictDryRun(feedbackId) {
    const fb = findFeedbackForReview(feedbackId);
    if (!fb) return null;

    const account = PBWorkbench.getAccount();
    const currentUser = String(account?.username || '').trim().toLowerCase();
    const submitter = String(fb.submitted_by_username || '').trim().toLowerCase();
    const cState = getConflictState(feedbackId);

    if (currentUser && submitter && currentUser === submitter) {
        cState.selfBlocked = true;
        cState.error = 'Self-approval bị chặn: người gửi góp ý không thể tự chạy duyệt.';
        renderMainView();
        return null;
    }

    const draft = getReviewDraft(fb);
    cState.loading = true;
    cState.error = '';
    cState.selfBlocked = false;
    renderMainView();

    try {
        const res = await PBWorkbench.apiJson(`/learning/feedback/${encodeURIComponent(feedbackId)}/review`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                project_id: state.projectId || 'default',
                decision: 'approve',
                dry_run: true,
                verified_correction: draft.verifiedCorrection,
                trigger_pattern: draft.triggerPattern || undefined,
                scope_type: draft.scopeType || 'project',
                target_doc_key: draft.targetDocKey || undefined,
                target_persona: draft.targetPersona || undefined,
                responsible_owner: draft.responsibleOwner || undefined,
                visibility: draft.visibility || 'internal',
                review_notes: draft.reviewNotes || ''
            })
        });

        const conflicts = Array.isArray(res?.conflicts) ? res.conflicts : [];
        cState.conflicts = conflicts;
        cState.selectedSupersedeIds = new Set(conflicts.map(c => c.rule_id).filter(Boolean));
        return res;
    } catch (err) {
        cState.error = err?.message || 'Không thể kiểm tra xung đột.';
        PBWorkbench.showToast(cState.error, err?.status === 403 ? 'warning' : 'error');
        return null;
    } finally {
        cState.loading = false;
        renderMainView();
    }
}

async function submitReviewDecision(feedbackId, decision, { supersedeSelected = false } = {}) {
    const fb = findFeedbackForReview(feedbackId);
    if (!fb) return;

    const draft = getReviewDraft(fb);
    const cState = getConflictState(feedbackId);

    let supersedeRuleIds = [];
    if (decision === 'approve' && supersedeSelected) {
        if (cState.conflicts === null) {
            const dryRes = await runConflictDryRun(feedbackId);
            if (!dryRes) return;
            if ((dryRes.conflicts || []).length === 0) {
                PBWorkbench.showToast('Không có quy tắc xung đột để supersede — bạn có thể bấm Approve trực tiếp.', 'info');
                return;
            }
        }
        supersedeRuleIds = Array.from(cState.selectedSupersedeIds);
        if (supersedeRuleIds.length === 0) {
            PBWorkbench.showToast('Vui lòng tick chọn ít nhất 1 quy tắc LR-xxx cần supersede.', 'warning');
            return;
        }
    }

    if (decision === 'approve' && !String(draft.verifiedCorrection || '').trim()) {
        PBWorkbench.showToast('Nội dung Verified Correction không được để trống khi phê duyệt.', 'warning');
        return;
    }

    try {
        const res = await PBWorkbench.apiJson(`/learning/feedback/${encodeURIComponent(feedbackId)}/review`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                project_id: state.projectId || 'default',
                decision,
                dry_run: false,
                verified_correction: draft.verifiedCorrection,
                trigger_pattern: draft.triggerPattern || undefined,
                scope_type: draft.scopeType || 'project',
                target_doc_key: draft.targetDocKey || undefined,
                target_persona: draft.targetPersona || undefined,
                responsible_owner: draft.responsibleOwner || undefined,
                visibility: draft.visibility || 'internal',
                supersede_rule_ids: supersedeRuleIds.length > 0 ? supersedeRuleIds : undefined,
                review_notes: draft.reviewNotes || ''
            })
        });

        state.conflictPreviews.delete(feedbackId);
        state.reviewDrafts.delete(feedbackId);

        if (decision === 'approve') {
            const code = res?.rule?.rule_code || 'LR-xxx';
            const supCount = (res?.superseded_rule_codes || []).length;
            PBWorkbench.showToast(
                supCount > 0
                    ? `Đã duyệt ${code} và supersede ${supCount} quy tắc (${res.superseded_rule_codes.join(', ')}).`
                    : `Đã duyệt quy tắc ${code} và nạp vào HSG reflective.`,
                'success',
                4800
            );
        } else if (decision === 'needs_info') {
            PBWorkbench.showToast('Đã chuyển góp ý sang trạng thái Yêu cầu bổ sung thông tin (needs_info).', 'info');
        } else {
            PBWorkbench.showToast('Đã từ chối góp ý.', 'info');
        }

        await loadSubTabData();
    } catch (err) {
        PBWorkbench.showToast(
            err?.message || 'Thao tác duyệt thất bại.',
            err?.status === 403 || err?.status === 409 ? 'warning' : 'error'
        );
    }
}

function openRevokeDialog(ruleId, ruleCode) {
    let dialog = document.getElementById(REVOKE_DIALOG_ID);
    if (!dialog) {
        dialog = document.createElement('dialog');
        dialog.id = REVOKE_DIALOG_ID;
        dialog.className = 'wb-dialog';
        dialog.setAttribute('aria-label', 'Thu hồi quy tắc tự học');
        document.body.appendChild(dialog);
        dialog.addEventListener('click', (e) => {
            if (e.target === dialog) dialog.close();
        });
    }

    dialog.innerHTML = `
        <div class="dialog-header">
            <h2><i class="fa-solid fa-ban" aria-hidden="true"></i> Thu hồi Quy tắc ${esc(ruleCode || ruleId)}</h2>
            <button type="button" class="btn btn-secondary btn-sm" id="pbRevokeClose">Đóng</button>
        </div>
        <form id="pbRevokeForm" style="margin-top: 0.75rem; display: flex; flex-direction: column; gap: 0.65rem;">
            <p class="dialog-body-text">
                Thao tác này sẽ chạy đủ <strong>3 bước Full HSG Purge</strong> (xóa vector, xóa memory &amp; waypoints, xóa cache truy vấn) nhưng vẫn giữ nguyên lịch sử trong sổ truy vết trách nhiệm.
            </p>
            <div class="form-group">
                <label for="pbRevokeReason">Lý do thu hồi <span style="color: var(--danger);">*</span></label>
                <textarea id="pbRevokeReason" rows="3" required placeholder="VD: Quy tắc đã lỗi thời theo v3 hoặc gây hiểu nhầm..."></textarea>
            </div>
            <div class="dialog-actions">
                <button type="button" class="btn btn-secondary" id="pbRevokeCancel">Hủy</button>
                <button type="submit" class="btn btn-danger" id="pbRevokeSubmit">Xác nhận Thu hồi (Revoke)</button>
            </div>
        </form>
    `;

    const close = () => dialog.close();
    dialog.querySelector('#pbRevokeClose')?.addEventListener('click', close);
    dialog.querySelector('#pbRevokeCancel')?.addEventListener('click', close);
    dialog.querySelector('#pbRevokeForm')?.addEventListener('submit', async (e) => {
        e.preventDefault();
        const reason = dialog.querySelector('#pbRevokeReason')?.value.trim() || '';
        if (!reason) {
            PBWorkbench.showToast('Vui lòng nhập lý do thu hồi.', 'warning');
            return;
        }
        const btn = dialog.querySelector('#pbRevokeSubmit');
        if (btn) btn.disabled = true;

        try {
            const res = await PBWorkbench.apiJson(`/learning/rules/${encodeURIComponent(ruleId)}/revoke`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    project_id: state.projectId || 'default',
                    reason
                })
            });
            close();
            PBWorkbench.showToast(
                `Đã thu hồi ${res?.rule_code || ruleCode || ruleId} (HSG purged: ${res?.hsg_purged ? 'yes' : 'cache invalidated'}).`,
                'success',
                4200
            );
            await loadSubTabData();
        } catch (err) {
            PBWorkbench.showToast(err?.message || 'Không thể thu hồi quy tắc.', 'error');
            if (btn) btn.disabled = false;
        }
    });

    dialog.showModal();
}

async function rateRule(ruleId, outcome) {
    if (PBWorkbench.isPortalOnly()) return;
    try {
        const res = await PBWorkbench.apiJson(`/learning/rules/${encodeURIComponent(ruleId)}/rate`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                project_id: state.projectId || 'default',
                outcome,
                source_surface: 'learning_hub'
            })
        });
        if (res?.auto_revalidated) {
            PBWorkbench.showToast(
                `Quy tắc ${res.rule_code} đã tự động chuyển sang needs_revalidation và dọn khỏi HSG.`,
                'warning',
                4800
            );
        } else {
            PBWorkbench.showToast(`Đã ghi nhận đánh giá '${outcome}' cho ${res?.rule_code || ruleId}.`, 'success', 2800);
        }
        await loadSubTabData();
    } catch (err) {
        PBWorkbench.showToast(err?.message || 'Không thể đánh giá quy tắc.', 'error');
    }
}

async function downloadAttributionExport(format) {
    if (PBWorkbench.isPortalOnly()) return;
    const fmt = format === 'xlsx' ? 'xlsx' : 'csv';
    const params = new URLSearchParams({
        project_id: state.projectId || 'default',
        format: fmt
    });
    if (state.ledgerFilters.username) params.set('username', state.ledgerFilters.username);
    if (state.ledgerFilters.docKey) params.set('doc_key', state.ledgerFilters.docKey);
    if (state.ledgerFilters.reqCode) params.set('req_code', state.ledgerFilters.reqCode);
    if (state.ledgerFilters.ruleCode) params.set('rule_code', state.ledgerFilters.ruleCode);

    try {
        const res = await PBWorkbench.apiFetch(`/learning/attribution?${params.toString()}`);
        if (!res.ok) {
            throw new Error(await PBWorkbench.extractApiError(res, 'Export failed.'));
        }
        const blob = await res.blob();
        const disp = res.headers.get('content-disposition') || '';
        const match = disp.match(/filename="?([^";\n]+)"?/i);
        const safeProj = String(state.projectId || 'default').replace(/[^a-zA-Z0-9_-]/g, '_');
        const fallbackName = `learning_attribution_${safeProj}.${fmt}`;
        const filename = (match?.[1] || fallbackName).replace(/[/\\]/g, '_');

        const objUrl = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = objUrl;
        a.download = filename;
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(objUrl), 2000);
        PBWorkbench.showToast(`Đã tải xuống ${filename}`, 'success', 2600);
    } catch (err) {
        PBWorkbench.showToast(err?.message || 'Xuất báo cáo thất bại.', 'error');
    }
}

function renderEffectivenessBar(rule) {
    const pos = Number(rule.positive_confirmations || 0);
    const neg = Number(rule.re_reported_errors || 0);
    const applied = Number(rule.times_applied || 0);
    const totalVotes = pos + neg;
    const posPct = totalVotes > 0 ? Math.round((pos / totalVotes) * 100) : 0;
    const negPct = totalVotes > 0 ? 100 - posPct : 0;

    return `
        <div class="lh-effect-wrap" title="Tỷ lệ hữu ích so với báo sai (unique users)">
            <div class="lh-effect-bar" role="progressbar" aria-valuenow="${posPct}" aria-valuemin="0" aria-valuemax="100">
                <div class="lh-effect-pos" style="width: ${posPct}%;"></div>
                <div class="lh-effect-neg" style="width: ${negPct}%;"></div>
            </div>
            <div class="lh-effect-stats">
                <span>Áp dụng: <strong>${esc(applied)}</strong></span>
                <span style="color: var(--success);">👍 ${esc(pos)}</span>
                <span style="color: var(--danger);">👎 ${esc(neg)}</span>
            </div>
        </div>
    `;
}

function renderQueueSubTab() {
    const isPortalOnly = PBWorkbench.isPortalOnly();
    const canApprove = !isPortalOnly && can('learning:approve');
    const account = PBWorkbench.getAccount();
    const currentUser = String(account?.username || '').trim().toLowerCase();

    const filterHtml = `
        <form class="lh-filter-bar" id="lhQueueFilterForm">
            <div class="form-group">
                <label for="lhQStatus">Trạng thái góp ý</label>
                <select id="lhQStatus">
                    <option value="pending_review" ${state.queueFilters.status === 'pending_review' ? 'selected' : ''}>Chờ duyệt (pending_review)</option>
                    <option value="needs_info" ${state.queueFilters.status === 'needs_info' ? 'selected' : ''}>Cần bổ sung (needs_info)</option>
                    <option value="approved_learned" ${state.queueFilters.status === 'approved_learned' ? 'selected' : ''}>Đã duyệt (approved_learned)</option>
                    <option value="rejected" ${state.queueFilters.status === 'rejected' ? 'selected' : ''}>Đã từ chối (rejected)</option>
                    <option value="all" ${state.queueFilters.status === 'all' ? 'selected' : ''}>Tất cả</option>
                </select>
            </div>
            <div class="form-group">
                <label for="lhQType">Loại góp ý</label>
                <select id="lhQType">
                    <option value="">Tất cả loại</option>
                    <option value="wrong_fact" ${state.queueFilters.feedbackType === 'wrong_fact' ? 'selected' : ''}>wrong_fact</option>
                    <option value="outdated_doc" ${state.queueFilters.feedbackType === 'outdated_doc' ? 'selected' : ''}>outdated_doc</option>
                    <option value="missing_context" ${state.queueFilters.feedbackType === 'missing_context' ? 'selected' : ''}>missing_context</option>
                    <option value="domain_rule" ${state.queueFilters.feedbackType === 'domain_rule' ? 'selected' : ''}>domain_rule</option>
                    <option value="hallucination" ${state.queueFilters.feedbackType === 'hallucination' ? 'selected' : ''}>hallucination</option>
                    <option value="tone_format" ${state.queueFilters.feedbackType === 'tone_format' ? 'selected' : ''}>tone_format</option>
                    <option value="stakeholder_decision" ${state.queueFilters.feedbackType === 'stakeholder_decision' ? 'selected' : ''}>stakeholder_decision</option>
                </select>
            </div>
            <div class="form-group">
                <label for="lhQDocKey">Document Key</label>
                <input type="text" id="lhQDocKey" placeholder="VD: srs-checkout" value="${esc(state.queueFilters.docKey)}">
            </div>
            <div class="form-group">
                <label for="lhQOwner">Chịu trách nhiệm</label>
                <input type="text" id="lhQOwner" placeholder="username" value="${esc(state.queueFilters.responsibleOwner)}">
            </div>
            <div class="lh-filter-actions">
                <button type="submit" class="btn btn-primary btn-sm">Lọc</button>
                <button type="button" class="btn btn-secondary btn-sm" data-lh-action="reset-queue-filters">Đặt lại</button>
            </div>
        </form>
    `;

    const feedbackCardsHtml = state.feedbackItems.length === 0
        ? `<div class="card"><div class="placeholder-item">Không có góp ý nào trong bộ lọc hiện tại.</div></div>`
        : state.feedbackItems.map((fb) => {
            const draft = getReviewDraft(fb);
            const cState = getConflictState(fb.id);
            const isFinal = fb.status === 'approved_learned' || fb.status === 'superseded';
            const isInternalLocked = String(fb.visibility || 'internal') === 'internal';
            const submitter = String(fb.submitted_by_username || 'unknown');
            const isSelf = Boolean(currentUser && submitter.toLowerCase() === currentUser);
            const docLabel = fb.doc_key
                ? `${fb.doc_key}${fb.doc_version ? `@${fb.doc_version}` : ''}${fb.unit_index !== null && fb.unit_index !== undefined ? ` #unit-${fb.unit_index}` : ''}`
                : 'General / No Doc Anchor';

            let conflictPanelHtml = '';
            if (cState.selfBlocked) {
                conflictPanelHtml = `<div class="lh-self-notice"><i class="fa-solid fa-shield-halved" aria-hidden="true"></i> ${esc(cState.error)}</div>`;
            } else if (cState.error) {
                conflictPanelHtml = `<div class="lh-conflict-box"><span style="color: var(--danger); font-size: 0.82rem;">${esc(cState.error)}</span></div>`;
            } else if (Array.isArray(cState.conflicts)) {
                if (cState.conflicts.length === 0) {
                    conflictPanelHtml = `
                        <div class="lh-conflict-box is-clean">
                            <span style="font-size: 0.82rem; font-weight: 600; color: var(--success);">
                                <i class="fa-solid fa-circle-check" aria-hidden="true"></i> Dry-Run Conflict Check: Không phát hiện quy tắc xung đột.
                            </span>
                        </div>
                    `;
                } else {
                    conflictPanelHtml = `
                        <div class="lh-conflict-box">
                            <strong style="font-size: 0.83rem;">
                                <i class="fa-solid fa-triangle-exclamation" aria-hidden="true"></i>
                                Phát hiện ${esc(cState.conflicts.length)} quy tắc đang active có khả năng xung đột — chọn để Supersede khi duyệt:
                            </strong>
                            ${cState.conflicts.map((cf) => {
                                const simPct = Math.round(Number(cf.similarity || 0) * 100);
                                const checked = cState.selectedSupersedeIds.has(cf.rule_id) ? 'checked' : '';
                                return `
                                    <label class="lh-conflict-item">
                                        <div style="display: flex; align-items: center; justify-content: space-between; gap: 0.5rem; flex-wrap: wrap;">
                                            <span>
                                                <input type="checkbox" class="lh-supersede-cb" data-feedback-id="${esc(fb.id)}" value="${esc(cf.rule_id)}" ${checked}>
                                                <strong class="code-font">${esc(cf.rule_code)}</strong>
                                                <span class="status-tag warning">Similarity ${esc(simPct)}%</span>
                                                <span class="status-tag muted">${esc(cf.conflict_reason)}</span>
                                            </span>
                                            <span class="pb-fw-meta-hint">Góp ý: @${esc(cf.contributed_by_username || '—')} · Owner: @${esc(cf.responsible_owner || '—')}</span>
                                        </div>
                                        <div><strong>Trigger:</strong> ${esc(cf.trigger_pattern)}</div>
                                        <div class="dh-markdown-body">${PBWorkbench.renderSafeMarkdown(cf.verified_correction || '')}</div>
                                    </label>
                                `;
                            }).join('')}
                        </div>
                    `;
                }
            }

            const reviewControlsHtml = (canApprove && !isFinal)
                ? `
                    ${isSelf ? `<div class="lh-self-notice"><i class="fa-solid fa-user-lock" aria-hidden="true"></i> <strong>Prevent Self-Approval:</strong> Bạn (@${esc(currentUser)}) là người gửi góp ý này nên nút Duyệt bị khóa. Hãy nhờ PM/BA/Tech Lead khác phê duyệt.</div>` : ''}
                    <div class="lh-review-fields">
                        <div class="form-group">
                            <label>Visibility Override (khi kích hoạt)</label>
                            <select class="lh-draft-input" data-feedback-id="${esc(fb.id)}" data-field="visibility" ${isInternalLocked ? 'disabled' : ''}>
                                <option value="internal" ${draft.visibility === 'internal' ? 'selected' : ''}>internal (Nội bộ)</option>
                                <option value="client_visible" ${draft.visibility === 'client_visible' ? 'selected' : ''}>client_visible (Hiển thị cho Client)</option>
                            </select>
                        </div>
                        <div class="form-group">
                            <label>Responsible Owner</label>
                            <input type="text" class="lh-draft-input" data-feedback-id="${esc(fb.id)}" data-field="responsibleOwner" value="${esc(draft.responsibleOwner)}" placeholder="username">
                        </div>
                        <div class="form-group">
                            <label>Scope Type</label>
                            <select class="lh-draft-input" data-feedback-id="${esc(fb.id)}" data-field="scopeType">
                                <option value="project" ${draft.scopeType === 'project' ? 'selected' : ''}>project</option>
                                <option value="source" ${draft.scopeType === 'source' ? 'selected' : ''}>source</option>
                                <option value="doc_key" ${draft.scopeType === 'doc_key' ? 'selected' : ''}>doc_key</option>
                                <option value="persona" ${draft.scopeType === 'persona' ? 'selected' : ''}>persona</option>
                            </select>
                        </div>
                        <div class="form-group">
                            <label>Target Doc Key</label>
                            <input type="text" class="lh-draft-input" data-feedback-id="${esc(fb.id)}" data-field="targetDocKey" value="${esc(draft.targetDocKey)}" placeholder="doc_key">
                        </div>
                        <div class="form-group">
                            <label>Target Persona (tùy chọn)</label>
                            <select class="lh-draft-input" data-feedback-id="${esc(fb.id)}" data-field="targetPersona">
                                <option value="" ${draft.targetPersona === '' ? 'selected' : ''}>Mọi persona</option>
                                <option value="developer" ${draft.targetPersona === 'developer' ? 'selected' : ''}>developer</option>
                                <option value="pm" ${draft.targetPersona === 'pm' ? 'selected' : ''}>pm</option>
                                <option value="ba" ${draft.targetPersona === 'ba' ? 'selected' : ''}>ba</option>
                                <option value="qc" ${draft.targetPersona === 'qc' ? 'selected' : ''}>qc</option>
                                <option value="tech_lead" ${draft.targetPersona === 'tech_lead' ? 'selected' : ''}>tech_lead</option>
                                <option value="client" ${draft.targetPersona === 'client' ? 'selected' : ''}>client</option>
                            </select>
                        </div>
                        <div class="form-group">
                            <label>Trigger Pattern</label>
                            <input type="text" class="lh-draft-input" data-feedback-id="${esc(fb.id)}" data-field="triggerPattern" value="${esc(draft.triggerPattern)}" placeholder="Tự suy xuất từ query nếu để trống">
                        </div>
                    </div>
                    <div class="form-group">
                        <label>Verified Correction (có thể tinh chỉnh trước khi Approve)</label>
                        <textarea rows="3" class="lh-draft-input" data-feedback-id="${esc(fb.id)}" data-field="verifiedCorrection">${esc(draft.verifiedCorrection)}</textarea>
                    </div>
                    <div class="form-group">
                        <label>Ghi chú duyệt (Review Notes)</label>
                        <input type="text" class="lh-draft-input" data-feedback-id="${esc(fb.id)}" data-field="reviewNotes" value="${esc(draft.reviewNotes)}" placeholder="Lý do duyệt / yêu cầu bổ sung / từ chối">
                    </div>
                    ${conflictPanelHtml}
                    <div class="lh-review-actions">
                        <div class="lh-filter-actions">
                            <button type="button" class="btn btn-secondary btn-sm" data-lh-action="dry-run-conflict" data-feedback-id="${esc(fb.id)}" ${cState.loading || isSelf ? 'disabled' : ''}>
                                <i class="fa-solid fa-magnifying-glass-chart" aria-hidden="true"></i>
                                ${cState.loading ? 'Đang kiểm tra...' : 'Kiểm tra xung đột (dry_run)'}
                            </button>
                        </div>
                        <div class="lh-filter-actions">
                            <button type="button" class="btn btn-secondary btn-sm" data-lh-action="review-decision" data-decision="needs_info" data-feedback-id="${esc(fb.id)}" ${isSelf ? 'disabled' : ''}>
                                Request Info
                            </button>
                            <button type="button" class="btn btn-danger btn-sm" data-lh-action="review-decision" data-decision="reject" data-feedback-id="${esc(fb.id)}" ${isSelf ? 'disabled' : ''}>
                                Reject
                            </button>
                            <button type="button" class="btn btn-amber btn-sm" data-lh-action="review-supersede" data-feedback-id="${esc(fb.id)}" ${isSelf ? 'disabled' : ''}>
                                Approve &amp; Supersede
                            </button>
                            <button type="button" class="btn btn-primary btn-sm" data-lh-action="review-decision" data-decision="approve" data-feedback-id="${esc(fb.id)}" ${isSelf ? 'disabled' : ''}>
                                <i class="fa-solid fa-check" aria-hidden="true"></i> Approve
                            </button>
                        </div>
                    </div>
                `
                : (!isFinal && !canApprove
                    ? `<div class="lh-self-notice">Bạn cần quyền <code>learning:approve</code> (PM / BA / Tech Lead / Admin) để phê duyệt góp ý này.</div>`
                    : (fb.review_notes ? `<div class="lh-rationale-box"><strong>Review Notes (@${esc(fb.reviewed_by_username || '—')}):</strong> ${esc(fb.review_notes)}</div>` : ''));

            return `
                <article class="lh-review-card" data-feedback-id="${esc(fb.id)}">
                    <div class="lh-card-head">
                        <div class="lh-badge-row">
                            <span class="status-tag ${statusTone(fb.status)}">${esc(fb.status)}</span>
                            <span class="status-tag ${severityTone(fb.severity)}">${esc(fb.severity || 'medium')}</span>
                            <span class="status-tag info">${esc(fb.feedback_type)}</span>
                            <span class="status-tag ${fb.visibility === 'client_visible' ? 'info' : 'muted'}">${esc(fb.visibility || 'internal')}</span>
                            <span class="status-tag muted">${esc(fb.source_surface || 'unknown')}</span>
                            <span class="status-tag muted"><i class="fa-regular fa-file-lines" aria-hidden="true"></i> ${esc(docLabel)}</span>
                        </div>
                        <div class="lh-badge-row">
                            <span class="status-tag muted">
                                <i class="fa-solid fa-user" aria-hidden="true"></i>
                                @${esc(submitter)} (${esc(personaLabel(fb.submitted_by_persona))})
                            </span>
                            <span class="status-tag muted">
                                Owner: @${esc(fb.responsible_owner || submitter)}
                            </span>
                            <span class="pb-fw-meta-hint">${esc(formatTs(fb.created_at))}</span>
                        </div>
                    </div>

                    <div class="lh-compare-grid">
                        <div class="lh-compare-pane is-wrong">
                            <div class="lh-pane-title"><i class="fa-solid fa-robot" aria-hidden="true"></i> AI trả lời sai</div>
                            ${fb.query_text ? `<div class="pb-fw-meta-hint"><strong>Query:</strong> ${esc(fb.query_text)}</div>` : ''}
                            <div class="lh-pane-body">${esc(fb.ai_original_answer || '— (Không có nội dung AI gốc)')}</div>
                            ${(fb.ai_provider_used || (fb.source_memory_ids || []).length > 0)
                                ? `<div class="pb-fw-meta-hint">Provider: ${esc(fb.ai_provider_used || '—')} ${fb.ai_model_used ? `/ ${esc(fb.ai_model_used)}` : ''} · Source chunks: ${esc((fb.source_memory_ids || []).length)}</div>`
                                : ''}
                        </div>
                        <div class="lh-compare-pane is-correction">
                            <div class="lh-pane-title"><i class="fa-solid fa-user-pen" aria-hidden="true"></i> Góp ý sửa của @${esc(submitter)} (${esc(personaLabel(fb.submitted_by_persona))})</div>
                            <div class="lh-pane-body dh-markdown-body">${PBWorkbench.renderSafeMarkdown(fb.user_correction_text || '')}</div>
                        </div>
                    </div>

                    ${fb.rationale ? `<div class="lh-rationale-box"><strong>Rationale / Bằng chứng:</strong> ${esc(fb.rationale)}</div>` : ''}

                    ${reviewControlsHtml}
                </article>
            `;
        }).join('');

    const revalSectionHtml = (!isPortalOnly && state.revalidationRules.length > 0)
        ? `
            <div style="margin-top: 0.75rem;">
                <div class="lh-section-title">
                    <i class="fa-solid fa-triangle-exclamation" style="color: var(--amber);" aria-hidden="true"></i>
                    Quy tắc cần tái thẩm định (<code>needs_revalidation</code>: ${esc(state.revalidationRules.length)})
                </div>
                <div class="lh-rules-list">
                    ${state.revalidationRules.map(r => renderRuleCard(r, { compact: true })).join('')}
                </div>
            </div>
        `
        : '';

    return `
        ${filterHtml}
        <div class="lh-queue-list">${feedbackCardsHtml}</div>
        ${revalSectionHtml}
    `;
}

function renderRuleCard(rule, { compact = false } = {}) {
    const isPortalOnly = PBWorkbench.isPortalOnly();
    const canApprove = !isPortalOnly && can('learning:approve');
    const status = String(rule.status || 'active');
    const docAnchor = rule.target_doc_key
        ? `${rule.target_doc_key}${rule.target_doc_version ? `@${rule.target_doc_version}` : ''}`
        : 'Project-wide';

    return `
        <article class="lh-rule-card" data-rule-id="${esc(rule.id)}">
            <div class="lh-card-head">
                <div class="lh-badge-row">
                    <button type="button" class="pb-attr-badge" data-lh-action="inspect-rule" data-rule-id="${esc(rule.id)}">
                        <span class="pb-attr-badge-code">${esc(rule.rule_code)}</span>
                    </button>
                    <span class="status-tag ${statusTone(status)}">${esc(status)}</span>
                    <span class="status-tag ${rule.visibility === 'client_visible' ? 'info' : 'muted'}">${esc(rule.visibility || 'internal')}</span>
                    <span class="status-tag muted">${esc(rule.scope_type || 'project')}</span>
                    <span class="status-tag muted"><i class="fa-regular fa-file-lines" aria-hidden="true"></i> ${esc(docAnchor)}</span>
                </div>
                ${renderEffectivenessBar(rule)}
            </div>

            <div>
                <div class="pb-fw-meta-hint"><strong>Trigger Pattern:</strong> ${esc(rule.trigger_pattern || '—')}</div>
                <div class="dh-markdown-body" style="margin-top: 0.35rem;">${PBWorkbench.renderSafeMarkdown(rule.verified_correction || '')}</div>
            </div>

            <div class="lh-review-actions">
                <div class="lh-badge-row">
                    <span class="status-tag muted">Góp ý: @${esc(rule.contributed_by_username || 'unknown')} (${esc(personaLabel(rule.contributed_by_persona))})</span>
                    <span class="status-tag muted">Duyệt: @${esc(rule.approved_by_username || 'unknown')}</span>
                    <span class="status-tag muted">Chịu trách nhiệm: @${esc(rule.responsible_owner || 'unknown')}</span>
                    <span class="pb-fw-meta-hint">${esc(formatTs(rule.approved_at))}</span>
                </div>
                <div class="lh-filter-actions">
                    ${(!isPortalOnly && status === 'active') ? `
                        <button type="button" class="btn btn-secondary btn-sm" data-lh-action="rate-rule" data-outcome="helpful" data-rule-id="${esc(rule.id)}" title="Đánh dấu quy tắc hữu ích">
                            👍 Helpful
                        </button>
                        <button type="button" class="btn btn-secondary btn-sm" data-lh-action="rate-rule" data-outcome="flagged_wrong" data-rule-id="${esc(rule.id)}" title="Báo quy tắc không chính xác">
                            👎 Flag Wrong
                        </button>
                    ` : ''}
                    ${(compact && !isPortalOnly) ? `
                        <button type="button" class="btn btn-primary btn-sm" data-lh-action="relearn-rule" data-rule-id="${esc(rule.id)}">
                            <i class="fa-solid fa-rotate" aria-hidden="true"></i> Góp ý cập nhật lại
                        </button>
                    ` : ''}
                    ${(canApprove && status !== 'revoked') ? `
                        <button type="button" class="btn btn-danger btn-sm" data-lh-action="open-revoke" data-rule-id="${esc(rule.id)}" data-rule-code="${esc(rule.rule_code)}">
                            <i class="fa-solid fa-ban" aria-hidden="true"></i> Revoke
                        </button>
                    ` : ''}
                </div>
            </div>
        </article>
    `;
}

function renderRulesSubTab() {
    const isPortalOnly = PBWorkbench.isPortalOnly();

    const filterHtml = `
        <form class="lh-filter-bar" id="lhRulesFilterForm">
            <div class="form-group">
                <label for="lhRStatus">Trạng thái</label>
                <select id="lhRStatus" ${isPortalOnly ? 'disabled' : ''}>
                    <option value="active" ${state.rulesFilters.status === 'active' ? 'selected' : ''}>Active</option>
                    <option value="needs_revalidation" ${state.rulesFilters.status === 'needs_revalidation' ? 'selected' : ''}>Needs Revalidation</option>
                    <option value="superseded" ${state.rulesFilters.status === 'superseded' ? 'selected' : ''}>Superseded</option>
                    <option value="revoked" ${state.rulesFilters.status === 'revoked' ? 'selected' : ''}>Revoked</option>
                    <option value="all" ${state.rulesFilters.status === 'all' ? 'selected' : ''}>All</option>
                </select>
            </div>
            <div class="form-group">
                <label for="lhRQuery">Tìm kiếm (từ khóa / LR-xxx)</label>
                <input type="text" id="lhRQuery" placeholder="Trigger hoặc correction..." value="${esc(state.rulesFilters.q)}">
            </div>
            <div class="form-group">
                <label for="lhRDocKey">Document Key</label>
                <input type="text" id="lhRDocKey" placeholder="VD: srs-checkout" value="${esc(state.rulesFilters.docKey)}">
            </div>
            <div class="form-group">
                <label for="lhROwner">Chịu trách nhiệm</label>
                <input type="text" id="lhROwner" placeholder="username" value="${esc(state.rulesFilters.responsibleOwner)}">
            </div>
            <div class="lh-filter-actions">
                <button type="submit" class="btn btn-primary btn-sm">Tìm quy tắc</button>
                <button type="button" class="btn btn-secondary btn-sm" data-lh-action="reset-rules-filters">Đặt lại</button>
            </div>
        </form>
    `;

    const listHtml = state.rules.length === 0
        ? `<div class="card"><div class="placeholder-item">Không tìm thấy quy tắc tự học nào phù hợp.</div></div>`
        : state.rules.map(r => renderRuleCard(r)).join('');

    return `
        ${filterHtml}
        <div class="lh-rules-list">${listHtml}</div>
    `;
}

function renderLedgerSubTab() {
    if (PBWorkbench.isPortalOnly()) {
        return `<div class="card"><div class="placeholder-item">Sổ truy vết nội bộ không khả dụng trên tài khoản Client Portal.</div></div>`;
    }

    const filterHtml = `
        <form class="lh-filter-bar" id="lhLedgerFilterForm">
            <div class="form-group">
                <label for="lhLUsername">Username (bất kỳ vai trò)</label>
                <input type="text" id="lhLUsername" placeholder="@username" value="${esc(state.ledgerFilters.username)}">
            </div>
            <div class="form-group">
                <label for="lhLOwner">Chịu trách nhiệm (Owner)</label>
                <input type="text" id="lhLOwner" placeholder="@owner" value="${esc(state.ledgerFilters.responsibleOwner)}">
            </div>
            <div class="form-group">
                <label for="lhLDocKey">Document Key</label>
                <input type="text" id="lhLDocKey" placeholder="doc_key" value="${esc(state.ledgerFilters.docKey)}">
            </div>
            <div class="form-group">
                <label for="lhLReqCode">Requirement Code</label>
                <input type="text" id="lhLReqCode" placeholder="REQ-001" value="${esc(state.ledgerFilters.reqCode)}">
            </div>
            <div class="form-group">
                <label for="lhLRuleCode">Rule Code</label>
                <input type="text" id="lhLRuleCode" placeholder="LR-001" value="${esc(state.ledgerFilters.ruleCode)}">
            </div>
            <div class="lh-filter-actions">
                <button type="submit" class="btn btn-primary btn-sm">Truy vết</button>
                <button type="button" class="btn btn-secondary btn-sm" data-lh-action="reset-ledger-filters">Đặt lại</button>
                <button type="button" class="btn btn-secondary btn-sm" data-lh-action="export-ledger" data-format="csv">
                    <i class="fa-solid fa-file-csv" aria-hidden="true"></i> Export CSV
                </button>
                <button type="button" class="btn btn-secondary btn-sm" data-lh-action="export-ledger" data-format="xlsx">
                    <i class="fa-solid fa-file-excel" aria-hidden="true"></i> Export XLSX
                </button>
            </div>
        </form>
    `;

    const rowsHtml = state.ledgerRows.length === 0
        ? `<div class="card"><div class="placeholder-item">Chưa có bản ghi truy vết nào khớp điều kiện lọc.</div></div>`
        : `
            <div class="card dh-table-wrap">
                <table class="data-table">
                    <thead>
                        <tr>
                            <th>Rule</th>
                            <th>Ai góp ý</th>
                            <th>Ai duyệt</th>
                            <th>Ai chịu trách nhiệm</th>
                            <th>Neo Tài liệu / Req</th>
                            <th>Hiệu quả</th>
                            <th>Supersede Timeline</th>
                        </tr>
                    </thead>
                    <tbody>
                        ${state.ledgerRows.map((row) => {
                            const chain = Array.isArray(row.lineage_chain) && row.lineage_chain.length > 0
                                ? row.lineage_chain
                                : [row.rule_code].filter(Boolean);
                            const timelineHtml = chain.map((code, idx) => {
                                const isCurrent = String(code).toUpperCase() === String(row.rule_code || '').toUpperCase();
                                const arrow = idx > 0 ? '<span aria-hidden="true">→</span>' : '';
                                return `${arrow}<button type="button" class="lh-timeline-node ${isCurrent ? 'is-current' : ''}" data-lh-action="filter-ledger-rule" data-rule-code="${esc(code)}">${esc(code)}</button>`;
                            }).join('');

                            const docInfo = row.target_doc_key
                                ? `${row.target_doc_key}${row.target_doc_version ? `@${row.target_doc_version}` : ''}`
                                : '—';

                            return `
                                <tr>
                                    <td>
                                        <div class="lh-badge-row">
                                            <button type="button" class="pb-attr-badge" data-lh-action="inspect-ledger-rule" data-rule-code="${esc(row.rule_code)}">
                                                <span class="pb-attr-badge-code">${esc(row.rule_code)}</span>
                                            </button>
                                            <span class="status-tag ${statusTone(row.status)}">${esc(row.status)}</span>
                                            <span class="status-tag ${row.visibility === 'client_visible' ? 'info' : 'muted'}">${esc(row.visibility)}</span>
                                        </div>
                                    </td>
                                    <td>
                                        <div><strong>@${esc(row.contributed_by_username || '—')}</strong></div>
                                        <div class="pb-fw-meta-hint">${esc(personaLabel(row.contributed_by_persona))} · ${esc(row.feedback_type || '')}</div>
                                    </td>
                                    <td>
                                        <div><strong>@${esc(row.approved_by_username || '—')}</strong></div>
                                        <div class="pb-fw-meta-hint">${esc(formatTs(row.approved_at))}</div>
                                    </td>
                                    <td><strong>@${esc(row.responsible_owner || '—')}</strong></td>
                                    <td>
                                        <div><code>${esc(docInfo)}</code></div>
                                        ${row.req_code ? `<div class="pb-fw-meta-hint">Req: <code>${esc(row.req_code)}</code></div>` : ''}
                                    </td>
                                    <td>
                                        <div class="mono-num" style="font-size: 0.78rem;">
                                            ${esc(row.times_applied ?? 0)} applied ·
                                            <span style="color: var(--success);">+${esc(row.positive_confirmations ?? 0)}</span> /
                                            <span style="color: var(--danger);">-${esc(row.re_reported_errors ?? 0)}</span>
                                        </div>
                                    </td>
                                    <td>
                                        <div class="lh-timeline">${timelineHtml}</div>
                                    </td>
                                </tr>
                            `;
                        }).join('')}
                    </tbody>
                </table>
            </div>
        `;

    return `${filterHtml}${rowsHtml}`;
}

function renderConflictPanel(fbId, cState) {
    if (!cState) return '';
    if (cState.selfBlocked) {
        return `<div class="lh-self-notice"><i class="fa-solid fa-shield-halved" aria-hidden="true"></i> ${esc(cState.error)}</div>`;
    }
    if (cState.error) {
        return `<div class="lh-conflict-box"><span style="color: var(--danger); font-size: 0.82rem;">${esc(cState.error)}</span></div>`;
    }
    if (!Array.isArray(cState.conflicts)) return '';
    if (cState.conflicts.length === 0) {
        return `
            <div class="lh-conflict-box is-clean">
                <span style="font-size: 0.82rem; font-weight: 600; color: var(--success);">
                    <i class="fa-solid fa-circle-check" aria-hidden="true"></i> Dry-Run Conflict Check: Không phát hiện quy tắc xung đột.
                </span>
            </div>
        `;
    }
    return `
        <div class="lh-conflict-box">
            <strong style="font-size: 0.83rem;">
                <i class="fa-solid fa-triangle-exclamation" aria-hidden="true"></i>
                Phát hiện ${esc(cState.conflicts.length)} quy tắc đang active có khả năng xung đột — chọn để Supersede khi duyệt:
            </strong>
            ${cState.conflicts.map((cf) => {
                const simPct = Math.round(Number(cf.similarity || 0) * 100);
                const checked = cState.selectedSupersedeIds.has(cf.rule_id) ? 'checked' : '';
                return `
                    <label class="lh-conflict-item">
                        <div style="display: flex; align-items: center; justify-content: space-between; gap: 0.5rem; flex-wrap: wrap;">
                            <span>
                                <input type="checkbox" class="lh-supersede-cb" data-feedback-id="${esc(fbId)}" value="${esc(cf.rule_id)}" ${checked}>
                                <strong class="code-font">${esc(cf.rule_code)}</strong>
                                <span class="status-tag warning">Similarity ${esc(simPct)}%</span>
                                <span class="status-tag muted">${esc(cf.conflict_reason)}</span>
                            </span>
                            <span class="pb-fw-meta-hint">Góp ý: @${esc(cf.contributed_by_username || '—')} · Owner: @${esc(cf.responsible_owner || '—')}</span>
                        </div>
                        <div><strong>Trigger:</strong> ${esc(cf.trigger_pattern)}</div>
                        <div class="dh-markdown-body">${renderSafeSanitizedMarkdown(cf.verified_correction || '')}</div>
                    </label>
                `;
            }).join('')}
        </div>
    `;
}

function renderProposedSubTab() {
    if (PBWorkbench.isPortalOnly()) {
        return `<div class="card"><div class="placeholder-item">Machine-Proposed Lessons không khả dụng trên tài khoản Client Portal.</div></div>`;
    }

    const canApprove = can('learning:approve');
    const account = PBWorkbench.getAccount();
    const currentUser = String(account?.username || '').trim().toLowerCase();

    const headerBanner = `
        <div class="lh-self-notice">
            <i class="fa-solid fa-robot" aria-hidden="true"></i>
            <strong>Machine-Proposed Lessons (<code>status=pending</code>):</strong>
            Các quy tắc <code>LR-n</code> do <code>@system_learner</code> tự động đề xuất từ cụm lỗi lặp lại sẽ <strong>chưa bao giờ</strong> được đưa vào RAG prompt cho tới khi thành viên có quyền <code>learning:approve</code> phê duyệt (2-person gate).
        </div>
    `;

    if (state.proposedRules.length === 0) {
        return `
            ${headerBanner}
            <div class="card">
                <div class="placeholder-item">
                    Hiện chưa có Machine-Proposed Lesson nào đang chờ phê duyệt (<code>status=pending</code>).
                </div>
            </div>
        `;
    }

    const cardsHtml = state.proposedRules.map((rule) => {
        const fbId = String(rule.feedback_id || '').trim();
        const fb = fbId ? findFeedbackForReview(fbId) : null;
        const draft = fb ? getReviewDraft(fb) : null;
        const cState = fbId ? getConflictState(fbId) : null;
        const contributor = String(rule.contributed_by_username || 'system_learner');
        const isSelf = Boolean(currentUser && contributor.toLowerCase() === currentUser);
        const proofCount = state.proposedProofCountMap.get(rule.id);
        const rationale = String(fb?.rationale || '').trim();
        const fbStatus = String(fb?.status || '').trim();
        const reviewNotes = String(fb?.review_notes || '').trim();
        const isInternalLocked = String(fb?.visibility || rule.visibility || 'internal') === 'internal';

        const controlsHtml = (canApprove && fbId && draft)
            ? `
                <div class="lh-review-fields">
                    <div class="form-group">
                        <label>Visibility (khi kích hoạt)</label>
                        <select class="lh-draft-input" data-feedback-id="${esc(fbId)}" data-field="visibility" ${isInternalLocked ? 'disabled' : ''}>
                            <option value="internal" ${draft.visibility === 'internal' ? 'selected' : ''}>internal (Nội bộ)</option>
                            <option value="client_visible" ${draft.visibility === 'client_visible' ? 'selected' : ''}>client_visible (Client)</option>
                        </select>
                    </div>
                    <div class="form-group">
                        <label>Responsible Owner</label>
                        <input type="text" class="lh-draft-input" data-feedback-id="${esc(fbId)}" data-field="responsibleOwner" value="${esc(draft.responsibleOwner)}" placeholder="username">
                    </div>
                    <div class="form-group">
                        <label>Trigger Pattern</label>
                        <input type="text" class="lh-draft-input" data-feedback-id="${esc(fbId)}" data-field="triggerPattern" value="${esc(draft.triggerPattern)}" placeholder="Trigger pattern...">
                    </div>
                    <div class="form-group">
                        <label>Ghi chú duyệt (Review Notes)</label>
                        <input type="text" class="lh-draft-input" data-feedback-id="${esc(fbId)}" data-field="reviewNotes" value="${esc(draft.reviewNotes)}" placeholder="Lý do duyệt / từ chối">
                    </div>
                </div>
                <div class="form-group">
                    <label>Proposed Verified Correction (có thể tinh chỉnh trước khi Approve)</label>
                    <textarea rows="3" class="lh-draft-input" data-feedback-id="${esc(fbId)}" data-field="verifiedCorrection">${esc(draft.verifiedCorrection)}</textarea>
                </div>
                ${renderConflictPanel(fbId, cState)}
                <div class="lh-review-actions">
                    <div class="lh-filter-actions">
                        <button type="button" class="btn btn-secondary btn-sm" data-lh-action="dry-run-conflict" data-feedback-id="${esc(fbId)}" ${(cState?.loading || isSelf) ? 'disabled' : ''}>
                            <i class="fa-solid fa-magnifying-glass-chart" aria-hidden="true"></i>
                            ${cState?.loading ? 'Đang kiểm tra...' : 'Kiểm tra xung đột (dry_run)'}
                        </button>
                    </div>
                    <div class="lh-filter-actions">
                        <button type="button" class="btn btn-danger btn-sm" data-lh-action="review-decision" data-decision="reject" data-feedback-id="${esc(fbId)}" ${isSelf ? 'disabled' : ''}>
                            <i class="fa-solid fa-xmark" aria-hidden="true"></i> Reject
                        </button>
                        <button type="button" class="btn btn-amber btn-sm" data-lh-action="review-supersede" data-feedback-id="${esc(fbId)}" ${isSelf ? 'disabled' : ''}>
                            Approve &amp; Supersede
                        </button>
                        <button type="button" class="btn btn-primary btn-sm" data-lh-action="review-decision" data-decision="approve" data-feedback-id="${esc(fbId)}" ${isSelf ? 'disabled' : ''}>
                            <i class="fa-solid fa-check" aria-hidden="true"></i> Approve
                        </button>
                    </div>
                </div>
            `
            : (!canApprove
                ? `<div class="lh-self-notice">Bạn cần quyền <code>learning:approve</code> (PM / BA / Tech Lead / Admin) để phê duyệt Machine-Proposed Lesson.</div>`
                : `<div class="lh-self-notice">Bản ghi đề xuất này chưa gắn <code>feedback_id</code> để duyệt trực tiếp.</div>`);

        return `
            <article class="lh-review-card" data-proposed-rule-id="${esc(rule.id)}" data-feedback-id="${esc(fbId)}">
                <div class="lh-card-head">
                    <div class="lh-badge-row">
                        <span class="pb-attr-badge">
                            <span class="pb-attr-badge-code">${esc(rule.rule_code || rule.id)}</span>
                        </span>
                        <span class="status-tag info">
                            <i class="fa-solid fa-robot" aria-hidden="true"></i> @${esc(contributor)}
                        </span>
                        <span class="status-tag ${statusTone(rule.status || 'pending')}">${esc(rule.status || 'pending')}</span>
                        ${fbStatus === 'needs_info' ? `<span class="status-tag warning">feedback: needs_info</span>` : ''}
                        <span class="status-tag ${rule.visibility === 'client_visible' ? 'info' : 'muted'}">${esc(rule.visibility || 'internal')}</span>
                        ${proofCount !== undefined ? `<span class="status-tag warning">proof_count: ${esc(proofCount)}</span>` : ''}
                    </div>
                    <div class="lh-badge-row">
                        <span class="status-tag muted">Scope: ${esc(rule.scope_type || 'project')}</span>
                        <span class="pb-fw-meta-hint">${esc(formatTs(rule.created_at || rule.updated_at))}</span>
                    </div>
                </div>

                <div>
                    <div class="pb-fw-meta-hint"><strong>Trigger Pattern:</strong> ${esc(rule.trigger_pattern || '—')}</div>
                    <div class="dh-markdown-body" style="margin-top: 0.35rem;">${renderSafeSanitizedMarkdown(rule.verified_correction || '')}</div>
                </div>

                ${rationale ? `<div class="lh-rationale-box"><strong>Evidence / Rationale:</strong> ${esc(rationale)}</div>` : ''}
                ${reviewNotes ? `<div class="lh-rationale-box"><strong>Review Notes (@${esc(fb?.reviewed_by_username || '—')}):</strong> ${esc(reviewNotes)}</div>` : ''}

                ${controlsHtml}
            </article>
        `;
    }).join('');

    return `
        ${headerBanner}
        <div class="lh-queue-list">${cardsHtml}</div>
    `;
}

function renderObservationsSubTab() {
    if (PBWorkbench.isPortalOnly()) {
        return `<div class="card"><div class="placeholder-item">Mistake Observations không khả dụng trên tài khoản Client Portal.</div></div>`;
    }

    const canApprove = can('learning:approve');

    const filterHtml = `
        <form class="lh-filter-bar" id="lhObsFilterForm">
            <div class="form-group">
                <label for="lhObsStatus">Trạng thái Observation</label>
                <select id="lhObsStatus">
                    <option value="active" ${state.observationFilters.status === 'active' ? 'selected' : ''}>Active</option>
                    <option value="superseded" ${state.observationFilters.status === 'superseded' ? 'selected' : ''}>Superseded</option>
                    <option value="ended" ${state.observationFilters.status === 'ended' ? 'selected' : ''}>Ended</option>
                    <option value="all" ${state.observationFilters.status === 'all' ? 'selected' : ''}>All</option>
                </select>
            </div>
            <div class="form-group">
                <label for="lhObsSeverity">Mức độ (Severity)</label>
                <select id="lhObsSeverity">
                    <option value="" ${state.observationFilters.severity === '' ? 'selected' : ''}>Tất cả</option>
                    <option value="critical" ${state.observationFilters.severity === 'critical' ? 'selected' : ''}>critical</option>
                    <option value="high" ${state.observationFilters.severity === 'high' ? 'selected' : ''}>high</option>
                    <option value="medium" ${state.observationFilters.severity === 'medium' ? 'selected' : ''}>medium</option>
                    <option value="low" ${state.observationFilters.severity === 'low' ? 'selected' : ''}>low</option>
                </select>
            </div>
            <div class="form-group">
                <label for="lhObsSubject">Subject</label>
                <input type="text" id="lhObsSubject" placeholder="VD: auth, db, api..." value="${esc(state.observationFilters.subject)}">
            </div>
            <div class="lh-filter-actions">
                <button type="submit" class="btn btn-primary btn-sm">Lọc</button>
                <button type="button" class="btn btn-secondary btn-sm" data-lh-action="reset-obs-filters">Đặt lại</button>
                ${canApprove ? `
                    <button type="button" class="btn btn-amber btn-sm" data-lh-action="run-consolidate" ${state.consolidating ? 'disabled' : ''}>
                        <i class="fa-solid ${state.consolidating ? 'fa-spinner fa-spin' : 'fa-wand-magic-sparkles'}" aria-hidden="true"></i>
                        ${state.consolidating ? 'Đang tổng hợp...' : 'Consolidate Now'}
                    </button>
                ` : ''}
            </div>
        </form>
    `;

    const summary = state.lastConsolidationSummary;
    const summaryBanner = summary
        ? `
            <div class="lh-consolidate-banner">
                <span>
                    <i class="fa-solid fa-circle-check" style="color: var(--success);" aria-hidden="true"></i>
                    <strong>Lần tổng hợp gần nhất (${esc(summary.mode || 'deterministic_fallback')}):</strong>
                    processed=${esc(summary.processed ?? 0)},
                    created=${esc(summary.created ?? 0)},
                    repeated=${esc(summary.repeated ?? 0)},
                    changed=${esc(summary.changed ?? 0)},
                    ended=${esc(summary.ended ?? 0)},
                    pitfalls v${esc(summary.page_version ?? 0)}
                </span>
            </div>
        `
        : '';

    const listHtml = state.observations.length === 0
        ? `<div class="card"><div class="placeholder-item">Chưa có Mistake Observation nào khớp bộ lọc hiện tại.</div></div>`
        : state.observations.map((obs) => {
            const obsId = String(obs.observation_id || '');
            const history = Array.isArray(obs.history) ? obs.history : [];
            const isExpanded = state.expandedObservationIds.has(obsId);
            const proofCount = Number(obs.proof_count || 1);
            const proposedRuleId = String(obs.proposed_rule_id || '').trim();

            const historyHtml = isExpanded
                ? `
                    <div class="lh-history-drawer" data-obs-history="${esc(obsId)}">
                        <div class="lh-pane-title">
                            <i class="fa-solid fa-clock-rotate-left" aria-hidden="true"></i>
                            Observation History (${esc(history.length)})
                        </div>
                        ${history.length === 0
                            ? `<div class="pb-fw-meta-hint">Chưa có bản ghi lịch sử tiến hóa.</div>`
                            : history.map((h) => `
                                <div class="lh-history-item">
                                    <div class="lh-badge-row">
                                        <span class="status-tag info">${esc(h.relation || 'created')}</span>
                                        <span class="pb-fw-meta-hint">${esc(formatTs(h.recorded_at))}</span>
                                        ${h.trigger_mistake_id ? `<span class="lh-chip">trigger: ${esc(h.trigger_mistake_id)}</span>` : ''}
                                    </div>
                                    ${h.previous_statement ? `<div class="pb-fw-meta-hint"><strong>Before:</strong> ${esc(h.previous_statement)}</div>` : ''}
                                    <div><strong>Statement:</strong> ${esc(h.new_statement || '')}</div>
                                </div>
                            `).join('')}
                    </div>
                `
                : '';

            return `
                <article class="lh-obs-card" data-observation-id="${esc(obsId)}">
                    <div class="lh-card-head">
                        <div class="lh-badge-row">
                            <strong class="code-font">${esc(obs.subject || 'general')} / ${esc(obs.facet || 'behavior')}</strong>
                            <span class="status-tag ${statusTone(obs.status || 'active')}">${esc(obs.status || 'active')}</span>
                            <span class="status-tag ${severityTone(obs.severity)}">${esc(obs.severity || 'medium')}</span>
                            <span class="status-tag ${obs.visibility === 'client_visible' ? 'info' : 'muted'}">${esc(obs.visibility || 'internal')}</span>
                            <span class="status-tag warning">proof_count: ${esc(proofCount)}</span>
                        </div>
                        <div class="lh-badge-row">
                            ${proposedRuleId ? `<span class="lh-chip">proposed_rule: ${esc(proposedRuleId)}</span>` : ''}
                            <span class="pb-fw-meta-hint">${esc(formatTs(obs.occurred_start))} → ${esc(formatTs(obs.occurred_end))}</span>
                        </div>
                    </div>

                    <div class="lh-obs-statement">${esc(obs.statement || '')}</div>

                    <div class="lh-review-actions">
                        <div class="lh-badge-row">
                            <span class="lh-chip">${esc(obsId)}</span>
                            <span class="pb-fw-meta-hint">Episodes: ${esc((obs.source_episode_ids || []).length)} · Source memories: ${esc((obs.source_memory_ids || []).length)}</span>
                        </div>
                        <div class="lh-filter-actions">
                            <button type="button" class="btn btn-secondary btn-sm" data-lh-action="toggle-obs-history" data-obs-id="${esc(obsId)}" aria-expanded="${isExpanded}">
                                <i class="fa-solid ${isExpanded ? 'fa-chevron-up' : 'fa-clock-rotate-left'}" aria-hidden="true"></i>
                                ${isExpanded ? 'Ẩn lịch sử' : `Xem lịch sử (${esc(history.length)})`}
                            </button>
                        </div>
                    </div>

                    ${historyHtml}
                </article>
            `;
        }).join('');

    return `
        ${filterHtml}
        ${summaryBanner}
        <div class="lh-obs-list">${listHtml}</div>
    `;
}

function renderPitfallsSubTab() {
    const isPortalOnly = PBWorkbench.isPortalOnly();
    const canApprove = !isPortalOnly && can('learning:approve');
    const page = state.pitfallsPage;

    if (!page) {
        return `<div class="card"><div class="placeholder-item">Chưa có dữ liệu Living Project Pitfalls Page cho dự án này.</div></div>`;
    }

    const obsIds = Array.isArray(page.based_on_observation_ids) ? page.based_on_observation_ids : [];
    const blocks = Array.isArray(page.blocks) ? page.blocks : [];
    const version = Number(page.version || 0);
    const visibility = String(page.visibility || (isPortalOnly ? 'client_visible' : 'internal'));
    const safeMarkdownHtml = renderSafeSanitizedMarkdown(page.content_md || '');

    const chipsHtml = obsIds.length > 0
        ? `
            <div class="lh-chip-list" aria-label="Based-on observation IDs">
                <span class="pb-fw-meta-hint"><strong>Based on (${esc(obsIds.length)}):</strong></span>
                ${obsIds.map((oid) => `<span class="lh-chip">${esc(oid)}</span>`).join('')}
            </div>
        `
        : `<div class="pb-fw-meta-hint">Chưa có observation đang active nào gắn với trang này.</div>`;

    const blocksHtml = blocks.length > 0
        ? `
            <div class="lh-obs-list" style="margin-top: 0.5rem;">
                ${blocks.map((blk) => {
                    const bObs = Array.isArray(blk.based_on_observation_ids) ? blk.based_on_observation_ids : [];
                    const notes = Array.isArray(blk.retracted_notes) ? blk.retracted_notes : [];
                    return `
                        <div class="lh-conflict-item" data-block-id="${esc(blk.block_id || '')}">
                            <div style="display: flex; align-items: center; justify-content: space-between; gap: 0.5rem; flex-wrap: wrap;">
                                <strong>${esc(blk.heading || blk.block_id || 'Pitfall')}</strong>
                                <div class="lh-badge-row">
                                    <span class="status-tag ${blk.visibility === 'client_visible' ? 'info' : 'muted'}">${esc(blk.visibility || 'internal')}</span>
                                    ${bObs.map((oid) => `<span class="lh-chip">${esc(oid)}</span>`).join('')}
                                </div>
                            </div>
                            <div class="dh-markdown-body">${renderSafeSanitizedMarkdown(blk.body_md || '')}</div>
                            ${notes.length > 0 ? notes.map((n) => `<div class="pb-fw-meta-hint">${esc(n)}</div>`).join('') : ''}
                        </div>
                    `;
                }).join('')}
            </div>
        `
        : '';

    return `
        <article class="lh-pitfalls-card">
            <div class="lh-pitfalls-meta">
                <div class="lh-badge-row">
                    <h3 style="margin: 0;">${esc(page.title || 'Project Pitfalls & Lessons')}</h3>
                    <span class="status-tag info">v${esc(version)}</span>
                    <span class="status-tag ${visibility === 'client_visible' ? 'info' : 'muted'}">${esc(visibility)}</span>
                    <span class="pb-fw-meta-hint">Cập nhật: ${esc(formatTs(page.updated_at))}</span>
                </div>
                <div class="lh-filter-actions">
                    ${canApprove ? `
                        <button type="button" class="btn btn-amber btn-sm" data-lh-action="run-consolidate" ${state.consolidating ? 'disabled' : ''}>
                            <i class="fa-solid ${state.consolidating ? 'fa-spinner fa-spin' : 'fa-wand-magic-sparkles'}" aria-hidden="true"></i>
                            ${state.consolidating ? 'Đang tổng hợp...' : 'Consolidate Now'}
                        </button>
                    ` : ''}
                    <button type="button" class="btn btn-secondary btn-sm" data-lh-action="refresh">
                        <i class="fa-solid fa-arrows-rotate" aria-hidden="true"></i> Tải lại
                    </button>
                </div>
            </div>

            ${chipsHtml}

            <div class="lh-pitfalls-body dh-markdown-body">
                ${safeMarkdownHtml || `<p class="pb-fw-meta-hint">Chưa có nội dung pitfalls nào được tổng hợp.</p>`}
            </div>

            ${blocksHtml}
        </article>
    `;
}

function renderMainView() {
    if (!hostContainer) return;
    ensureStyles();

    const isPortalOnly = PBWorkbench.isPortalOnly();
    if (isPortalOnly && INTERNAL_ONLY_SUBTABS.has(state.activeSubTab)) {
        state.activeSubTab = 'rules';
    }
    const pendingCount = state.feedbackItems.filter(f => f.status === 'pending_review').length;
    const revalCount = state.revalidationRules.length;
    const activeRulesCount = state.rules.filter(r => r.status === 'active').length;
    const proposedCount = state.proposedRules.length;
    const obsCount = state.observations.length;

    let bodyHtml = '';
    if (state.loading) {
        bodyHtml = `<div class="card"><div class="placeholder-item"><i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> Đang tải dữ liệu Self-Learning Hub...</div></div>`;
    } else if (state.error) {
        bodyHtml = `
            <div class="card" style="border-left: 3px solid var(--danger);">
                <p style="color: var(--danger); margin-bottom: 0.5rem;">${esc(state.error)}</p>
                <button type="button" class="btn btn-secondary btn-sm" data-lh-action="refresh">Thử lại</button>
            </div>
        `;
    } else if (state.activeSubTab === 'queue') {
        bodyHtml = renderQueueSubTab();
    } else if (state.activeSubTab === 'proposed') {
        bodyHtml = renderProposedSubTab();
    } else if (state.activeSubTab === 'observations') {
        bodyHtml = renderObservationsSubTab();
    } else if (state.activeSubTab === 'pitfalls') {
        bodyHtml = renderPitfallsSubTab();
    } else if (state.activeSubTab === 'rules') {
        bodyHtml = renderRulesSubTab();
    } else {
        bodyHtml = renderLedgerSubTab();
    }

    hostContainer.innerHTML = `
        <div class="lh-shell">
            <div class="view-header">
                <div>
                    <h2>AI Feedback &amp; Self-Learning Hub</h2>
                    <p class="description-text">
                        Hàng đợi phê duyệt chống đầu độc tri thức, kho quy tắc đã học (<code>LR-xxx</code>), tổng hợp lỗi tự động và Living Project Pitfalls (Project: <code>${esc(state.projectId)}</code>).
                    </p>
                </div>
                <div class="dh-header-actions">
                    <button type="button" class="btn btn-primary btn-sm" data-lh-action="new-feedback">
                        <i class="fa-solid fa-plus" aria-hidden="true"></i> Góp ý / Dạy AI mới
                    </button>
                    <button type="button" class="btn btn-secondary btn-sm" data-lh-action="refresh">
                        <i class="fa-solid fa-arrows-rotate" aria-hidden="true"></i> Làm mới
                    </button>
                </div>
            </div>

            <div class="lh-kpi-strip">
                <div class="lh-kpi-card">
                    <span class="lh-kpi-label">Chờ phê duyệt (Pending Review)</span>
                    <span class="lh-kpi-value">${esc(pendingCount)}</span>
                </div>
                <div class="lh-kpi-card">
                    <span class="lh-kpi-label">Cần tái thẩm định (Needs Revalidation)</span>
                    <span class="lh-kpi-value">${esc(revalCount)}</span>
                </div>
                <div class="lh-kpi-card">
                    <span class="lh-kpi-label">Quy tắc đang hiển thị</span>
                    <span class="lh-kpi-value">${esc(state.activeSubTab === 'rules' ? state.rules.length : activeRulesCount)}</span>
                </div>
                ${!isPortalOnly ? `
                    <div class="lh-kpi-card">
                        <span class="lh-kpi-label">Machine-Proposed / Observations</span>
                        <span class="lh-kpi-value">${esc(proposedCount)} / ${esc(obsCount)}</span>
                    </div>
                ` : `
                    <div class="lh-kpi-card">
                        <span class="lh-kpi-label">Living Pitfalls Version</span>
                        <span class="lh-kpi-value">v${esc(state.pitfallsPage?.version ?? 0)}</span>
                    </div>
                `}
            </div>

            <div class="dh-view-tabs" role="tablist" aria-label="AI Learning Hub Sections">
                <button type="button" role="tab" class="dh-view-tab ${state.activeSubTab === 'queue' ? 'active' : ''}" data-lh-action="switch-subtab" data-subtab="queue" aria-selected="${state.activeSubTab === 'queue'}">
                    <i class="fa-solid fa-inbox" aria-hidden="true"></i> Review Queue
                </button>
                ${!isPortalOnly ? `
                    <button type="button" role="tab" class="dh-view-tab ${state.activeSubTab === 'proposed' ? 'active' : ''}" data-lh-action="switch-subtab" data-subtab="proposed" aria-selected="${state.activeSubTab === 'proposed'}">
                        <i class="fa-solid fa-robot" aria-hidden="true"></i> Machine-Proposed Lessons
                    </button>
                    <button type="button" role="tab" class="dh-view-tab ${state.activeSubTab === 'observations' ? 'active' : ''}" data-lh-action="switch-subtab" data-subtab="observations" aria-selected="${state.activeSubTab === 'observations'}">
                        <i class="fa-solid fa-microscope" aria-hidden="true"></i> Mistake Observations
                    </button>
                ` : ''}
                <button type="button" role="tab" class="dh-view-tab ${state.activeSubTab === 'pitfalls' ? 'active' : ''}" data-lh-action="switch-subtab" data-subtab="pitfalls" aria-selected="${state.activeSubTab === 'pitfalls'}">
                    <i class="fa-solid fa-shield-cat" aria-hidden="true"></i> Project Pitfalls Page
                </button>
                <button type="button" role="tab" class="dh-view-tab ${state.activeSubTab === 'rules' ? 'active' : ''}" data-lh-action="switch-subtab" data-subtab="rules" aria-selected="${state.activeSubTab === 'rules'}">
                    <i class="fa-solid fa-book-bookmark" aria-hidden="true"></i> Learned Rules Registry
                </button>
                ${!isPortalOnly ? `
                    <button type="button" role="tab" class="dh-view-tab ${state.activeSubTab === 'ledger' ? 'active' : ''}" data-lh-action="switch-subtab" data-subtab="ledger" aria-selected="${state.activeSubTab === 'ledger'}">
                        <i class="fa-solid fa-user-check" aria-hidden="true"></i> Ai góp ý &amp; Chịu trách nhiệm?
                    </button>
                ` : ''}
            </div>

            ${bodyHtml}
        </div>
    `;
}

function bindContainerEvents(container) {
    if (!container || container._lhEventsBound) return;
    container._lhEventsBound = true;

    container.addEventListener('input', (e) => {
        const draftEl = e.target?.closest?.('.lh-draft-input');
        if (!draftEl) return;
        const fbId = draftEl.getAttribute('data-feedback-id');
        const field = draftEl.getAttribute('data-field');
        const fb = findFeedbackForReview(fbId);
        if (fb && field) {
            const draft = getReviewDraft(fb);
            draft[field] = draftEl.value;
        }
    });

    container.addEventListener('change', (e) => {
        const cb = e.target?.closest?.('.lh-supersede-cb');
        if (cb) {
            const fbId = cb.getAttribute('data-feedback-id');
            const cState = getConflictState(fbId);
            if (cb.checked) cState.selectedSupersedeIds.add(cb.value);
            else cState.selectedSupersedeIds.delete(cb.value);
            return;
        }

        const draftEl = e.target?.closest?.('.lh-draft-input');
        if (draftEl) {
            const fbId = draftEl.getAttribute('data-feedback-id');
            const field = draftEl.getAttribute('data-field');
            const fb = findFeedbackForReview(fbId);
            if (fb && field) {
                const draft = getReviewDraft(fb);
                draft[field] = draftEl.value;
            }
        }
    });

    container.addEventListener('submit', (e) => {
        const form = e.target;
        if (!form) return;

        if (form.id === 'lhQueueFilterForm') {
            e.preventDefault();
            state.queueFilters.status = container.querySelector('#lhQStatus')?.value || 'pending_review';
            state.queueFilters.feedbackType = container.querySelector('#lhQType')?.value || '';
            state.queueFilters.docKey = container.querySelector('#lhQDocKey')?.value.trim() || '';
            state.queueFilters.responsibleOwner = container.querySelector('#lhQOwner')?.value.trim() || '';
            loadSubTabData();
        } else if (form.id === 'lhObsFilterForm') {
            e.preventDefault();
            state.observationFilters.status = container.querySelector('#lhObsStatus')?.value || 'active';
            state.observationFilters.severity = container.querySelector('#lhObsSeverity')?.value || '';
            state.observationFilters.subject = container.querySelector('#lhObsSubject')?.value.trim() || '';
            loadSubTabData();
        } else if (form.id === 'lhRulesFilterForm') {
            e.preventDefault();
            state.rulesFilters.status = container.querySelector('#lhRStatus')?.value || 'active';
            state.rulesFilters.q = container.querySelector('#lhRQuery')?.value.trim() || '';
            state.rulesFilters.docKey = container.querySelector('#lhRDocKey')?.value.trim() || '';
            state.rulesFilters.responsibleOwner = container.querySelector('#lhROwner')?.value.trim() || '';
            loadSubTabData();
        } else if (form.id === 'lhLedgerFilterForm') {
            e.preventDefault();
            state.ledgerFilters.username = container.querySelector('#lhLUsername')?.value.trim() || '';
            state.ledgerFilters.responsibleOwner = container.querySelector('#lhLOwner')?.value.trim() || '';
            state.ledgerFilters.docKey = container.querySelector('#lhLDocKey')?.value.trim() || '';
            state.ledgerFilters.reqCode = container.querySelector('#lhLReqCode')?.value.trim() || '';
            state.ledgerFilters.ruleCode = container.querySelector('#lhLRuleCode')?.value.trim() || '';
            loadSubTabData();
        }
    });

    container.addEventListener('click', (e) => {
        const btn = e.target?.closest?.('[data-lh-action]');
        if (!btn) return;
        const action = btn.getAttribute('data-lh-action');

        if (action === 'switch-subtab') {
            const sub = btn.getAttribute('data-subtab');
            if (sub && VALID_SUBTABS.has(sub)) {
                const targetSub = (PBWorkbench.isPortalOnly() && INTERNAL_ONLY_SUBTABS.has(sub))
                    ? 'rules'
                    : sub;
                if (targetSub !== state.activeSubTab) {
                    state.activeSubTab = targetSub;
                    loadSubTabData();
                }
            }
        } else if (action === 'refresh') {
            loadSubTabData();
        } else if (action === 'run-consolidate') {
            triggerManualConsolidation();
        } else if (action === 'toggle-obs-history') {
            const obsId = btn.getAttribute('data-obs-id');
            if (obsId) {
                if (state.expandedObservationIds.has(obsId)) {
                    state.expandedObservationIds.delete(obsId);
                } else {
                    state.expandedObservationIds.add(obsId);
                }
                renderMainView();
            }
        } else if (action === 'reset-obs-filters') {
            state.observationFilters = { status: 'active', severity: '', subject: '' };
            loadSubTabData();
        } else if (action === 'new-feedback') {
            openFeedbackModal({
                sourceSurface: 'pm_search',
                projectId: state.projectId,
                sourceId: state.sourceId,
                branch: state.branch,
                onFeedbackSubmitted: () => {
                    if (state.activeSubTab === 'queue') loadSubTabData();
                }
            });
        } else if (action === 'reset-queue-filters') {
            state.queueFilters = { status: 'pending_review', feedbackType: '', docKey: '', submittedBy: '', responsibleOwner: '' };
            loadSubTabData();
        } else if (action === 'reset-rules-filters') {
            state.rulesFilters = { status: 'active', q: '', docKey: '', contributedBy: '', responsibleOwner: '' };
            loadSubTabData();
        } else if (action === 'reset-ledger-filters') {
            state.ledgerFilters = { username: '', responsibleOwner: '', docKey: '', reqCode: '', ruleCode: '' };
            loadSubTabData();
        } else if (action === 'dry-run-conflict') {
            const fbId = btn.getAttribute('data-feedback-id');
            if (fbId) runConflictDryRun(fbId);
        } else if (action === 'review-decision') {
            const fbId = btn.getAttribute('data-feedback-id');
            const decision = btn.getAttribute('data-decision');
            if (fbId && decision) submitReviewDecision(fbId, decision, { supersedeSelected: false });
        } else if (action === 'review-supersede') {
            const fbId = btn.getAttribute('data-feedback-id');
            if (fbId) submitReviewDecision(fbId, 'approve', { supersedeSelected: true });
        } else if (action === 'open-revoke') {
            const ruleId = btn.getAttribute('data-rule-id');
            const ruleCode = btn.getAttribute('data-rule-code');
            if (ruleId) openRevokeDialog(ruleId, ruleCode);
        } else if (action === 'rate-rule') {
            const ruleId = btn.getAttribute('data-rule-id');
            const outcome = btn.getAttribute('data-outcome');
            if (ruleId && outcome) rateRule(ruleId, outcome);
        } else if (action === 'relearn-rule') {
            const ruleId = btn.getAttribute('data-rule-id');
            const rule = state.revalidationRules.find(r => r.id === ruleId) || state.rules.find(r => r.id === ruleId);
            if (rule) {
                openFeedbackModal({
                    sourceSurface: 'pm_search',
                    projectId: state.projectId,
                    sourceId: rule.source_id || state.sourceId,
                    branch: rule.branch || state.branch,
                    docKey: rule.target_doc_key || '',
                    docVersion: rule.target_doc_version || '',
                    queryText: rule.trigger_pattern || '',
                    initialCorrection: rule.verified_correction || '',
                    responsibleOwner: rule.responsible_owner || '',
                    defaultFeedbackType: 'outdated_doc',
                    onFeedbackSubmitted: () => loadSubTabData()
                });
            }
        } else if (action === 'inspect-rule') {
            const ruleId = btn.getAttribute('data-rule-id');
            const rule = state.rules.find(r => r.id === ruleId) || state.revalidationRules.find(r => r.id === ruleId);
            if (rule) openRuleLineagePopover(rule, { projectId: state.projectId });
        } else if (action === 'inspect-ledger-rule') {
            const ruleCode = btn.getAttribute('data-rule-code');
            const row = state.ledgerRows.find(r => r.rule_code === ruleCode);
            if (row) openRuleLineagePopover(row, { projectId: state.projectId });
        } else if (action === 'filter-ledger-rule') {
            const ruleCode = btn.getAttribute('data-rule-code');
            if (ruleCode) {
                state.ledgerFilters.ruleCode = ruleCode;
                loadSubTabData();
            }
        } else if (action === 'export-ledger') {
            const fmt = btn.getAttribute('data-format') || 'csv';
            downloadAttributionExport(fmt);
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
        hostContainer = document.getElementById('learningHubTab');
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

    const searchParams = payload.searchParams || new URLSearchParams(window.location.search);
    const subParam = searchParams.get('sub') || searchParams.get('subtab') || searchParams.get('tab');
    if (subParam && VALID_SUBTABS.has(subParam)) {
        state.activeSubTab = (PBWorkbench.isPortalOnly() && INTERNAL_ONLY_SUBTABS.has(subParam))
            ? 'rules'
            : subParam;
    } else if (PBWorkbench.isPortalOnly() && INTERNAL_ONLY_SUBTABS.has(state.activeSubTab)) {
        state.activeSubTab = 'rules';
    }
    const ruleCodeParam = searchParams.get('rule_code');
    if (ruleCodeParam) {
        state.ledgerFilters.ruleCode = ruleCodeParam;
        if (!PBWorkbench.isPortalOnly() && !subParam) {
            state.activeSubTab = 'ledger';
        }
    }

    const noDataYet = (
        state.feedbackItems.length === 0 &&
        state.rules.length === 0 &&
        state.ledgerRows.length === 0 &&
        state.proposedRules.length === 0 &&
        state.observations.length === 0 &&
        !state.pitfallsPage
    );
    if (ctxChanged || contextDirty || noDataYet) {
        contextDirty = false;
        await loadSubTabData();
    } else {
        renderMainView();
    }
}

export async function init({ container } = {}) {
    if (!initialized) {
        initialized = true;
        hostContainer = container || document.getElementById('learningHubTab');
        if (hostContainer) {
            bindContainerEvents(hostContainer);
        }
    }
}

PBWorkbench.registerTabHooks('learningHubTab', onActivate);

PBWorkbench.subscribeContext((nextCtx) => {
    const tabEl = hostContainer || document.getElementById('learningHubTab');
    const nextProj = nextCtx?.projectId || 'default';
    const nextSrc = nextCtx?.sourceId || '';
    const nextBr = nextCtx?.branch || 'main';

    if (nextProj === state.projectId && nextSrc === state.sourceId && nextBr === state.branch) {
        return;
    }

    state.projectId = nextProj;
    state.sourceId = nextSrc;
    state.branch = nextBr;
    state.conflictPreviews.clear();
    state.reviewDrafts.clear();
    state.proposedFeedbackMap.clear();
    state.proposedProofCountMap.clear();
    state.expandedObservationIds.clear();
    state.pitfallsPage = null;
    state.lastConsolidationSummary = null;

    if (tabEl && tabEl.classList.contains('active')) {
        loadSubTabData();
    } else {
        contextDirty = true;
    }
});

PBWorkbench.subscribeAccount(() => {
    const tabEl = hostContainer || document.getElementById('learningHubTab');
    if (tabEl && tabEl.classList.contains('active')) {
        renderMainView();
    }
});

export default {
    init,
    onActivate
};
