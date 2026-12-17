/**
 * ProjectBrain v3.1 — Reusable Inline AI Feedback & Attribution Widget (`feedback_widget.js`)
 *
 * Implements M8 (`AC-LEARN-01`, `AC-LEARN-03`, `AC-LEARN-05` / Q3):
 * - Clickable Attribution Badges (`[LR-042 · Góp ý: @ba_linh (BA) · Duyệt: @pm_huy · Chịu trách nhiệm: @dev_nam]`)
 *   opening a rule lineage popover/dialog.
 * - Role-aware feedback controls:
 *   - Internal users (`!PBWorkbench.isPortalOnly()`): renders BOTH `👍 Chính xác`
 *     (`POST /learning/rules/{rule_id}/rate`) AND `👎 Báo sai & Dạy lại AI`
 *     (`POST /learning/feedback`).
 *   - Client users (`PBWorkbench.isPortalOnly() === true`): HIDES `👍` and all
 *     `/rate` controls completely, rendering ONLY `👎 Góp ý / Báo sai`
 *     (`POST /learning/feedback` with `visibility: 'client_visible'`).
 * - Strict XSS safety: every dynamic value goes through `PBWorkbench.escapeHTML`
 *   or `PBWorkbench.renderSafeMarkdown`.
 */

import { PBWorkbench } from './workbench_bridge.js';

const STYLE_ID = 'pb-feedback-widget-styles';
const FEEDBACK_DIALOG_ID = 'pbFeedbackCorrectionDialog';
const LINEAGE_DIALOG_ID = 'pbRuleLineageDialog';
const CLIENT_MAX_CORRECTION_CHARS = 4000;
const INTERNAL_MAX_CORRECTION_CHARS = 16000;

const VALID_FEEDBACK_TYPES = [
    { value: 'wrong_fact', label: 'Sai sự thật / Logic sai (wrong_fact)' },
    { value: 'outdated_doc', label: 'Tài liệu đã lỗi thời (outdated_doc)' },
    { value: 'missing_context', label: 'Thiếu ngữ cảnh nghiệp vụ (missing_context)' },
    { value: 'domain_rule', label: 'Quy tắc nghiệp vụ (domain_rule)' },
    { value: 'hallucination', label: 'AI suy diễn / bịa đặt (hallucination)' },
    { value: 'tone_format', label: 'Định dạng / Văn phong (tone_format)' },
    { value: 'stakeholder_decision', label: 'Quyết định của Stakeholder (stakeholder_decision)' }
];

const VALID_SEVERITIES = [
    { value: 'medium', label: 'Medium' },
    { value: 'high', label: 'High' },
    { value: 'critical', label: 'Critical' },
    { value: 'low', label: 'Low' }
];

const esc = (v) => PBWorkbench.escapeHTML(v);

const badgeRegistry = new Map();
let badgeCounter = 0;
let globalClickListenerBound = false;

function ensureStyles() {
    if (typeof document === 'undefined') return;
    if (document.getElementById(STYLE_ID)) return;
    const style = document.createElement('style');
    style.id = STYLE_ID;
    style.textContent = `
        .pb-fw-root {
            display: flex;
            flex-direction: column;
            gap: 0.5rem;
            margin-top: 0.65rem;
            padding: 0.6rem 0.75rem;
            border-radius: var(--radius-sm, 6px);
            background: var(--bg-elevated, #edf2f7);
            border: 1px solid var(--border-subtle, #d5dfe8);
        }
        .pb-fw-badges-row {
            display: flex;
            align-items: center;
            gap: 0.4rem;
            flex-wrap: wrap;
        }
        .pb-fw-badges-label {
            font-size: 0.74rem;
            font-weight: 600;
            color: var(--text-muted, #475569);
            display: inline-flex;
            align-items: center;
            gap: 0.3rem;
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
        .pb-fw-actions-row {
            display: flex;
            align-items: center;
            justify-content: space-between;
            gap: 0.5rem;
            flex-wrap: wrap;
        }
        .pb-fw-btn-group {
            display: inline-flex;
            align-items: center;
            gap: 0.45rem;
            flex-wrap: wrap;
        }
        .pb-fw-meta-hint {
            font-size: 0.73rem;
            color: var(--text-muted, #475569);
        }
        .pb-fw-context-preview {
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
            gap: 0.65rem;
            padding: 0.65rem;
            border-radius: var(--radius-sm, 6px);
            background: var(--bg-elevated, #edf2f7);
            border: 1px solid var(--border-subtle, #d5dfe8);
            font-size: 0.8rem;
            margin-bottom: 0.75rem;
        }
        .pb-fw-preview-box {
            max-height: 140px;
            overflow-y: auto;
            white-space: pre-wrap;
            word-break: break-word;
            font-size: 0.78rem;
            color: var(--text-primary, #0f172a);
            margin-top: 0.25rem;
        }
        .pb-fw-lineage-chain {
            display: flex;
            align-items: center;
            gap: 0.35rem;
            flex-wrap: wrap;
            padding: 0.55rem 0.7rem;
            border-radius: var(--radius-sm, 6px);
            background: var(--bg-canvas, #f4f7f9);
            border: 1px solid var(--border-subtle, #d5dfe8);
        }
        .pb-fw-lineage-node {
            font-family: var(--font-mono, monospace);
            font-size: 0.76rem;
            padding: 0.16rem 0.48rem;
            border-radius: 999px;
            border: 1px solid var(--border-strong, #b8c7d6);
            background: var(--bg-surface, #ffffff);
        }
        .pb-fw-lineage-node.is-current {
            border-color: var(--brand, #0f766e);
            background: var(--brand-tint, rgba(15, 118, 110, 0.11));
            color: var(--brand, #0f766e);
            font-weight: 700;
        }
        .pb-fw-char-counter {
            font-size: 0.73rem;
            color: var(--text-muted, #475569);
            text-align: right;
            margin-top: 0.2rem;
        }
        .pb-fw-char-counter.is-over {
            color: var(--danger, #dc2626);
            font-weight: 600;
        }
        .pb-fw-flag-list {
            display: flex;
            flex-direction: column;
            gap: 0.3rem;
            padding: 0.5rem 0.65rem;
            border-radius: var(--radius-sm, 6px);
            background: var(--amber-tint, rgba(180, 83, 9, 0.12));
            border: 1px solid color-mix(in oklab, var(--amber, #b45309) 35%, transparent);
            font-size: 0.8rem;
        }
        .pb-fw-flag-item {
            display: flex;
            align-items: center;
            gap: 0.45rem;
        }
        .pb-fw-grid-2 {
            display: grid;
            grid-template-columns: repeat(2, minmax(0, 1fr));
            gap: 0.75rem;
        }
        @media (max-width: 700px) {
            .pb-fw-grid-2 {
                grid-template-columns: 1fr;
            }
        }
    `;
    document.head.appendChild(style);
}

function normalizePersonaShort(persona) {
    const raw = String(persona || 'developer').trim().toLowerCase();
    const map = {
        ba: 'BA',
        pm: 'PM',
        qc: 'QC',
        developer: 'DEV',
        tech_lead: 'TECH_LEAD',
        client: 'CLIENT'
    };
    return map[raw] || raw.toUpperCase();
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

function normalizeRule(raw) {
    if (!raw || typeof raw !== 'object') return null;
    const ruleId = String(raw.rule_id || raw.id || '').trim();
    const ruleCode = String(raw.rule_code || 'LR-000').trim();
    const contributor = String(raw.contributed_by || raw.contributed_by_username || 'unknown').trim().replace(/^@+/, '');
    const persona = String(raw.persona || raw.contributed_by_persona || 'developer').trim().toLowerCase();
    const approver = String(raw.approved_by || raw.approved_by_username || 'unknown').trim().replace(/^@+/, '');
    const owner = String(raw.responsible_owner || contributor || 'unknown').trim().replace(/^@+/, '');
    return {
        rule_id: ruleId,
        rule_code: ruleCode,
        contributed_by: contributor,
        persona,
        approved_by: approver,
        responsible_owner: owner,
        approved_at: raw.approved_at || null,
        status: String(raw.status || 'active'),
        visibility: String(raw.visibility || 'internal'),
        scope_type: String(raw.scope_type || 'project'),
        target_doc_key: raw.target_doc_key || null,
        target_doc_version: raw.target_doc_version || null,
        trigger_pattern: raw.trigger_pattern || '',
        verified_correction: raw.verified_correction || '',
        superseded_by_rule_code: raw.superseded_by_rule_code || null,
        supersedes_rule_codes: Array.isArray(raw.supersedes_rule_codes) ? raw.supersedes_rule_codes : [],
        lineage_chain: Array.isArray(raw.lineage_chain) ? raw.lineage_chain : []
    };
}

function normalizeRulesList(appliedRules) {
    if (!Array.isArray(appliedRules)) return [];
    return appliedRules.map(normalizeRule).filter(Boolean);
}

function registerBadgeRule(rule) {
    badgeCounter += 1;
    const key = `pbr_${badgeCounter}`;
    if (badgeRegistry.size > 500) {
        const firstKey = badgeRegistry.keys().next().value;
        if (firstKey) badgeRegistry.delete(firstKey);
    }
    badgeRegistry.set(key, rule);
    return key;
}

function ensureGlobalBadgeListener() {
    if (typeof document === 'undefined' || globalClickListenerBound) return;
    globalClickListenerBound = true;
    document.addEventListener('click', (e) => {
        const btn = e.target?.closest?.('[data-pb-attr-badge]');
        if (!btn) return;
        const badgeKey = btn.getAttribute('data-pb-attr-badge');
        const rule = badgeRegistry.get(badgeKey);
        if (rule) {
            e.preventDefault();
            openRuleLineagePopover(rule);
        }
    });
}

function getOrCreateDialog(id, ariaLabel, extraClass = 'wb-dialog') {
    let dialog = document.getElementById(id);
    if (!dialog) {
        dialog = document.createElement('dialog');
        dialog.id = id;
        dialog.className = extraClass;
        dialog.setAttribute('aria-label', ariaLabel);
        document.body.appendChild(dialog);
        dialog.addEventListener('click', (e) => {
            if (e.target === dialog) dialog.close();
        });
    }
    return dialog;
}

/**
 * Render clickable Attribution Badges HTML for applied learned rules.
 * Format: `[LR-042 · Góp ý: @ba_linh (BA) · Duyệt: @pm_huy · Chịu trách nhiệm: @dev_nam]`
 */
export function renderAttributionBadges(appliedRules) {
    ensureStyles();
    ensureGlobalBadgeListener();
    const list = normalizeRulesList(appliedRules);
    if (list.length === 0) return '';

    const badgesHtml = list.map((rule) => {
        const key = registerBadgeRule(rule);
        const personaLabel = normalizePersonaShort(rule.persona);
        return `
            <button type="button"
                class="pb-attr-badge"
                data-pb-attr-badge="${esc(key)}"
                data-rule-code="${esc(rule.rule_code)}"
                title="Xem chi tiết nguồn gốc & lịch sử quy tắc ${esc(rule.rule_code)}">
                <span class="pb-attr-badge-code">[${esc(rule.rule_code)}</span>
                <span>· Góp ý: @${esc(rule.contributed_by)} (${esc(personaLabel)})</span>
                <span>· Duyệt: @${esc(rule.approved_by)}</span>
                <span>· Chịu trách nhiệm: @${esc(rule.responsible_owner)}]</span>
            </button>
        `;
    }).join('');

    return `
        <div class="pb-fw-badges-row" role="list" aria-label="Applied Learned Rule Attributions">
            <span class="pb-fw-badges-label"><i class="fa-solid fa-graduation-cap" aria-hidden="true"></i> Tri thức đã áp dụng:</span>
            ${badgesHtml}
        </div>
    `;
}

function renderLineageContent(rule, ledgerRow) {
    const merged = { ...rule, ...(ledgerRow || {}) };
    const chain = Array.isArray(merged.lineage_chain) && merged.lineage_chain.length > 0
        ? merged.lineage_chain
        : [merged.rule_code].filter(Boolean);
    const visCls = merged.visibility === 'client_visible' ? 'info' : 'muted';
    const statusCls = merged.status === 'active'
        ? 'success'
        : (merged.status === 'needs_revalidation' ? 'warning' : (merged.status === 'revoked' ? 'danger' : 'muted'));

    const chainHtml = chain.map((code, idx) => {
        const isCurrent = String(code).toUpperCase() === String(merged.rule_code || '').toUpperCase();
        const arrow = idx > 0 ? '<span aria-hidden="true">→</span>' : '';
        return `${arrow}<span class="pb-fw-lineage-node ${isCurrent ? 'is-current' : ''}">${esc(code)}</span>`;
    }).join('');

    const docAnchor = merged.target_doc_key
        ? `${merged.target_doc_key}${merged.target_doc_version ? `@${merged.target_doc_version}` : ''}`
        : 'Project-wide';

    return `
        <div class="dialog-header">
            <h2><i class="fa-solid fa-code-branch" aria-hidden="true"></i> Chi tiết Quy tắc ${esc(merged.rule_code)}</h2>
            <button type="button" class="btn btn-secondary btn-sm" id="pbLineageClose">Đóng</button>
        </div>
        <div class="pb-fw-badges-row" style="margin: 0.65rem 0;">
            <span class="status-tag ${statusCls}">${esc(merged.status || 'active')}</span>
            <span class="status-tag ${visCls}">${esc(merged.visibility || 'internal')}</span>
            <span class="status-tag muted">${esc(merged.scope_type || 'project')}</span>
            <span class="status-tag muted"><i class="fa-regular fa-file-lines" aria-hidden="true"></i> ${esc(docAnchor)}</span>
        </div>
        <div class="dh-meta-facts-grid" style="margin-bottom: 0.75rem;">
            <div><strong>Góp ý bởi:</strong> @${esc(merged.contributed_by_username || merged.contributed_by || 'unknown')} (${esc(normalizePersonaShort(merged.contributed_by_persona || merged.persona))})</div>
            <div><strong>Phê duyệt bởi:</strong> @${esc(merged.approved_by_username || merged.approved_by || 'unknown')}</div>
            <div><strong>Chịu trách nhiệm:</strong> @${esc(merged.responsible_owner || 'unknown')}</div>
            <div><strong>Thời điểm duyệt:</strong> ${esc(formatTs(merged.approved_at))}</div>
            ${merged.req_code ? `<div><strong>Requirement:</strong> <code>${esc(merged.req_code)}</code></div>` : ''}
            ${merged.times_applied !== undefined ? `<div><strong>Đã áp dụng:</strong> ${esc(merged.times_applied)} lần (+${esc(merged.positive_confirmations ?? 0)} / -${esc(merged.re_reported_errors ?? 0)})</div>` : ''}
        </div>
        ${merged.trigger_pattern ? `
            <div style="margin-bottom: 0.65rem;">
                <div class="pb-fw-badges-label" style="margin-bottom: 0.2rem;">Trigger Pattern</div>
                <div class="card" style="padding: 0.55rem 0.7rem; font-size: 0.84rem;">${esc(merged.trigger_pattern)}</div>
            </div>
        ` : ''}
        ${merged.verified_correction ? `
            <div style="margin-bottom: 0.65rem;">
                <div class="pb-fw-badges-label" style="margin-bottom: 0.2rem;">Nội dung chuẩn hóa đã duyệt (Verified Correction)</div>
                <div class="card dh-markdown-body" style="padding: 0.6rem 0.75rem;">${PBWorkbench.renderSafeMarkdown(merged.verified_correction)}</div>
            </div>
        ` : ''}
        <div>
            <div class="pb-fw-badges-label" style="margin-bottom: 0.25rem;">Chuỗi kế thừa / Thay thế (Lineage Chain)</div>
            <div class="pb-fw-lineage-chain">${chainHtml || '<span>Không có dữ liệu chuỗi kế thừa.</span>'}</div>
        </div>
    `;
}

/**
 * Open a modal/popover displaying exact attribution and supersede lineage for an applied rule.
 */
export async function openRuleLineagePopover(rawRule, opts = {}) {
    if (typeof document === 'undefined') return;
    ensureStyles();
    const rule = normalizeRule(rawRule);
    if (!rule) return;

    const dialog = getOrCreateDialog(LINEAGE_DIALOG_ID, `Chi tiết quy tắc ${rule.rule_code}`, 'wb-dialog wb-dialog-lg');
    dialog.innerHTML = renderLineageContent(rule, null);
    dialog.querySelector('#pbLineageClose')?.addEventListener('click', () => dialog.close());
    if (!dialog.open) dialog.showModal();

    // Enrich with full lineage only when user is internal (`portal:only` cannot call /learning/attribution)
    if (!PBWorkbench.isPortalOnly() && rule.rule_code) {
        const ctx = PBWorkbench.getContext();
        const projectId = opts.projectId || ctx.projectId || 'default';
        try {
            const params = new URLSearchParams({
                project_id: projectId,
                rule_code: rule.rule_code,
                format: 'json'
            });
            const data = await PBWorkbench.apiJson(`/learning/attribution?${params.toString()}`);
            const rows = Array.isArray(data?.rows)
                ? data.rows
                : (Array.isArray(data?.attribution) ? data.attribution : (Array.isArray(data?.items) ? data.items : (Array.isArray(data) ? data : [])));
            const matched = rows.find(r => String(r.rule_code || '').toUpperCase() === rule.rule_code.toUpperCase()) || rows[0];
            if (matched && dialog.open) {
                dialog.innerHTML = renderLineageContent(rule, matched);
                dialog.querySelector('#pbLineageClose')?.addEventListener('click', () => dialog.close());
            }
        } catch (_) {
            // Keep initial metadata if enrichment endpoint is unavailable
        }
    }
}

async function rateAppliedRules(rules, outcome, opts = {}) {
    if (PBWorkbench.isPortalOnly()) {
        return { skipped: true, reason: 'portal_only' };
    }
    const ctx = PBWorkbench.getContext();
    const projectId = opts.projectId || ctx.projectId || 'default';
    const sourceSurface = opts.sourceSurface || 'pm_search';
    const queryText = opts.queryText || '';
    const notes = opts.notes || '';

    const results = [];
    for (const rule of rules) {
        const rid = rule.rule_id || rule.id;
        if (!rid) continue;
        const res = await PBWorkbench.apiJson(`/learning/rules/${encodeURIComponent(rid)}/rate`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                project_id: projectId,
                outcome,
                source_surface: sourceSurface,
                query_text: queryText,
                notes
            })
        });
        results.push(res);
    }
    return { skipped: false, results };
}

/**
 * Open the correction / feedback submission modal (`POST /learning/feedback`).
 * Enforces `AC-LEARN-05` / Q3: `client` (`portal:only`) is restricted to `client_visible`,
 * `<= 4000` chars, no internal IDs, and no `/rate` controls.
 */
export function openFeedbackModal(opts = {}) {
    if (typeof document === 'undefined') return;
    ensureStyles();

    const isPortalOnly = PBWorkbench.isPortalOnly();
    const ctx = PBWorkbench.getContext();
    const projectId = opts.projectId || ctx.projectId || 'default';
    const sourceId = opts.sourceId ?? ctx.sourceId ?? '';
    const branch = opts.branch || (ctx.branch && ctx.branch !== '%' ? ctx.branch : 'main');
    const sourceSurface = opts.sourceSurface || 'pm_search';
    const queryText = String(opts.queryText || '');
    const aiAnswer = String(opts.aiAnswer || '');
    const providerUsed = String(opts.providerUsed || '');
    const modelUsed = String(opts.modelUsed || '');
    const docKey = String(opts.docKey || '');
    const docVersion = String(opts.docVersion || '');
    const unitIndex = opts.unitIndex !== undefined && opts.unitIndex !== null && opts.unitIndex !== '' ? Number(opts.unitIndex) : null;
    const requirementId = isPortalOnly ? '' : String(opts.requirementId || '');
    const sourceMemoryIds = isPortalOnly ? [] : (Array.isArray(opts.sourceMemoryIds) ? opts.sourceMemoryIds : []);
    const appliedRules = normalizeRulesList(opts.appliedLearnedRules);
    const maxChars = isPortalOnly ? CLIENT_MAX_CORRECTION_CHARS : INTERNAL_MAX_CORRECTION_CHARS;

    const dialog = getOrCreateDialog(FEEDBACK_DIALOG_ID, 'Góp ý & Dạy lại AI', 'wb-dialog wb-dialog-lg');

    const typeOptions = VALID_FEEDBACK_TYPES.map(t => {
        const sel = opts.defaultFeedbackType === t.value ? ' selected' : '';
        return `<option value="${esc(t.value)}"${sel}>${esc(t.label)}</option>`;
    }).join('');
    const sevOptions = VALID_SEVERITIES.map(s => {
        const sel = (opts.defaultSeverity || 'medium') === s.value ? ' selected' : '';
        return `<option value="${esc(s.value)}"${sel}>${esc(s.label)}</option>`;
    }).join('');

    const internalRateFlagBlock = (!isPortalOnly && appliedRules.length > 0)
        ? `
            <div class="pb-fw-flag-list">
                <strong><i class="fa-solid fa-triangle-exclamation" aria-hidden="true"></i> Quy tắc đã áp dụng cho câu trả lời này:</strong>
                ${appliedRules.map((r, i) => `
                    <label class="pb-fw-flag-item">
                        <input type="checkbox" class="pb-fw-flag-rule-cb" value="${esc(r.rule_id)}" ${r.rule_id ? '' : 'disabled'} data-idx="${i}">
                        <span>Đánh dấu quy tắc <code>${esc(r.rule_code)}</code> là chưa chính xác (<code>flagged_wrong</code>)</span>
                    </label>
                `).join('')}
            </div>
        `
        : '';

    const visibilityFieldHtml = isPortalOnly
        ? `
            <div class="form-group">
                <label>Phạm vi hiển thị (Visibility)</label>
                <div class="status-tag info">client_visible · Tự động gửi vào hàng đợi duyệt nội bộ</div>
            </div>
        `
        : `
            <div class="form-group">
                <label for="pbFbVisibility">Phạm vi hiển thị (Visibility)</label>
                <select id="pbFbVisibility">
                    <option value="internal" selected>internal (Chỉ đội ngũ nội bộ)</option>
                    <option value="client_visible">client_visible (Khách hàng cũng thấy khi duyệt)</option>
                </select>
            </div>
        `;

    const contextPreviewHtml = (queryText || aiAnswer)
        ? `
            <div class="pb-fw-context-preview">
                <div>
                    <strong>Câu hỏi / Ngữ cảnh (${esc(sourceSurface)})</strong>
                    <div class="pb-fw-preview-box">${esc(queryText || '—')}</div>
                </div>
                <div>
                    <strong>Câu trả lời AI gốc ${providerUsed ? `(${esc(providerUsed)}${modelUsed ? `/${esc(modelUsed)}` : ''})` : ''}</strong>
                    <div class="pb-fw-preview-box">${esc(aiAnswer.slice(0, 1200) || '—')}</div>
                </div>
            </div>
        `
        : '';

    dialog.innerHTML = `
        <div class="dialog-header">
            <h2><i class="fa-solid fa-comment-medical" aria-hidden="true"></i> ${isPortalOnly ? 'Góp ý / Báo sai cho đội ngũ dự án' : 'Báo sai & Dạy lại AI'}</h2>
            <button type="button" class="btn btn-secondary btn-sm" id="pbFbModalClose">Đóng</button>
        </div>
        <form id="pbFbForm" style="margin-top: 0.75rem; display: flex; flex-direction: column; gap: 0.65rem;">
            ${contextPreviewHtml}
            <div class="pb-fw-grid-2">
                <div class="form-group">
                    <label for="pbFbType">Loại góp ý (Feedback Type)</label>
                    <select id="pbFbType" required>${typeOptions}</select>
                </div>
                <div class="form-group">
                    <label for="pbFbSeverity">Mức độ nghiêm trọng (Severity)</label>
                    <select id="pbFbSeverity" required>${sevOptions}</select>
                </div>
            </div>
            <div class="pb-fw-grid-2">
                ${visibilityFieldHtml}
                <div class="form-group">
                    <label for="pbFbOwner">Người chịu trách nhiệm xác minh (Responsible Owner)</label>
                    <input type="text" id="pbFbOwner" placeholder="VD: ba_linh hoặc dev_nam (tùy chọn)" value="${esc(opts.responsibleOwner || '')}">
                </div>
            </div>
            <div class="pb-fw-grid-2">
                <div class="form-group">
                    <label for="pbFbDocKey">Tài liệu liên quan (doc_key)</label>
                    <input type="text" id="pbFbDocKey" placeholder="VD: srs-checkout" value="${esc(docKey)}" ${isPortalOnly && docKey ? 'readonly' : ''}>
                </div>
                <div class="form-group">
                    <label for="pbFbDocVer">Phiên bản tài liệu (doc_version)</label>
                    <input type="text" id="pbFbDocVer" placeholder="VD: v2" value="${esc(docVersion)}" ${isPortalOnly && docVersion ? 'readonly' : ''}>
                </div>
            </div>
            ${internalRateFlagBlock}
            <div class="form-group">
                <label for="pbFbCorrection">Nội dung đúng / Góp ý sửa lỗi <span style="color: var(--danger);">*</span></label>
                <textarea id="pbFbCorrection" rows="4" required maxlength="${maxChars}" placeholder="Mô tả thông tin chính xác hoặc quy tắc AI cần tuân theo...">${esc(opts.initialCorrection || '')}</textarea>
                <div class="pb-fw-char-counter" id="pbFbCounter">0 / ${maxChars} ký tự</div>
            </div>
            <div class="form-group">
                <label for="pbFbRationale">Lý do / Bằng chứng (Rationale)</label>
                <textarea id="pbFbRationale" rows="2" maxlength="4000" placeholder="Trích dẫn điều khoản, ticket, hoặc quyết định họp..."></textarea>
            </div>
            <div class="dialog-actions">
                <button type="button" class="btn btn-secondary" id="pbFbModalCancel">Hủy</button>
                <button type="submit" class="btn btn-primary" id="pbFbSubmitBtn">
                    <i class="fa-solid fa-paper-plane" aria-hidden="true"></i> Gửi góp ý chờ duyệt
                </button>
            </div>
        </form>
    `;

    const close = () => dialog.close();
    dialog.querySelector('#pbFbModalClose')?.addEventListener('click', close);
    dialog.querySelector('#pbFbModalCancel')?.addEventListener('click', close);

    const textarea = dialog.querySelector('#pbFbCorrection');
    const counter = dialog.querySelector('#pbFbCounter');
    const updateCounter = () => {
        const len = (textarea?.value || '').length;
        if (counter) {
            counter.textContent = `${len} / ${maxChars} ký tự`;
            counter.classList.toggle('is-over', len > maxChars);
        }
    };
    textarea?.addEventListener('input', updateCounter);
    updateCounter();

    dialog.querySelector('#pbFbForm')?.addEventListener('submit', async (e) => {
        e.preventDefault();
        const correctionText = (textarea?.value || '').trim();
        if (!correctionText) {
            PBWorkbench.showToast('Vui lòng nhập nội dung góp ý sửa lỗi.', 'warning');
            return;
        }
        if (isPortalOnly && correctionText.length > CLIENT_MAX_CORRECTION_CHARS) {
            PBWorkbench.showToast(`Góp ý khách hàng tối đa ${CLIENT_MAX_CORRECTION_CHARS} ký tự.`, 'warning');
            return;
        }

        const submitBtn = dialog.querySelector('#pbFbSubmitBtn');
        if (submitBtn) submitBtn.disabled = true;

        try {
            const payload = {
                project_id: projectId,
                source_id: sourceId || '__default__',
                branch: branch || 'main',
                source_surface: sourceSurface,
                feedback_type: dialog.querySelector('#pbFbType')?.value || 'wrong_fact',
                severity: dialog.querySelector('#pbFbSeverity')?.value || 'medium',
                doc_key: dialog.querySelector('#pbFbDocKey')?.value.trim() || undefined,
                doc_version: dialog.querySelector('#pbFbDocVer')?.value.trim() || undefined,
                unit_index: Number.isInteger(unitIndex) ? unitIndex : undefined,
                query_text: queryText,
                ai_original_answer: aiAnswer,
                ai_provider_used: providerUsed || undefined,
                ai_model_used: modelUsed || undefined,
                user_correction_text: correctionText,
                rationale: dialog.querySelector('#pbFbRationale')?.value.trim() || '',
                responsible_owner: dialog.querySelector('#pbFbOwner')?.value.trim() || undefined,
                visibility: isPortalOnly
                    ? 'client_visible'
                    : (dialog.querySelector('#pbFbVisibility')?.value || 'internal')
            };

            if (!isPortalOnly) {
                if (requirementId) payload.requirement_id = requirementId;
                if (sourceMemoryIds.length > 0) payload.source_memory_ids = sourceMemoryIds;
            }

            const created = await PBWorkbench.apiJson('/learning/feedback', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload)
            });

            if (!isPortalOnly) {
                const flaggedIds = Array.from(dialog.querySelectorAll('.pb-fw-flag-rule-cb:checked'))
                    .map(cb => cb.value)
                    .filter(Boolean);
                if (flaggedIds.length > 0) {
                    const rulesToFlag = appliedRules.filter(r => flaggedIds.includes(r.rule_id));
                    await rateAppliedRules(rulesToFlag, 'flagged_wrong', {
                        projectId,
                        sourceSurface,
                        queryText,
                        notes: correctionText.slice(0, 500)
                    }).catch(() => null);
                }
            }

            close();
            PBWorkbench.showToast(
                `Đã ghi nhận góp ý (${created?.id || created?.feedback?.id || 'pending_review'}). Quy tắc sẽ có hiệu lực sau khi được phê duyệt.`,
                'success',
                4800
            );
            if (typeof opts.onFeedbackSubmitted === 'function') {
                opts.onFeedbackSubmitted(created);
            }
        } catch (err) {
            PBWorkbench.showToast(err?.message || 'Không thể gửi góp ý.', 'error');
            if (submitBtn) submitBtn.disabled = false;
        }
    });

    dialog.showModal();
}

/**
 * Mount the reusable inline feedback & attribution widget into `containerEl`.
 *
 * @param {HTMLElement} containerEl
 * @param {object} opts
 *   `{ sourceSurface, queryText, aiAnswer, providerUsed, modelUsed, docKey, docVersion, unitIndex, requirementId, sourceMemoryIds, appliedLearnedRules, projectId, sourceId, branch, onFeedbackSubmitted, onRuleRated }`
 */
export function mountFeedbackWidget(containerEl, opts = {}) {
    if (!containerEl) return null;
    ensureStyles();
    ensureGlobalBadgeListener();

    const appliedRules = normalizeRulesList(opts.appliedLearnedRules);
    let ratedHelpful = false;
    let ratingBusy = false;

    const render = () => {
        const isPortalOnly = PBWorkbench.isPortalOnly();
        const badgesHtml = renderAttributionBadges(appliedRules);
        const rateableRules = appliedRules.filter(r => Boolean(r.rule_id));

        // CRITICAL SECURITY RULE (`AC-LEARN-05` / Q3):
        // Never render `👍` or any `/rate` control for `client` (`portal:only`).
        const helpfulBtnHtml = !isPortalOnly
            ? `
                <button type="button"
                    class="btn btn-sm ${ratedHelpful ? 'btn-primary' : 'btn-secondary'}"
                    data-pb-fw-action="rate-helpful"
                    ${ratingBusy ? 'disabled' : ''}>
                    <i class="fa-regular fa-thumbs-up" aria-hidden="true"></i>
                    ${ratedHelpful ? 'Đã xác nhận' : 'Chính xác'}
                </button>
            `
            : '';

        const reportBtnLabel = isPortalOnly ? 'Góp ý / Báo sai' : 'Báo sai & Dạy lại AI';
        const metaHint = opts.providerUsed
            ? `<span class="pb-fw-meta-hint">Model: ${esc(opts.providerUsed)}${opts.modelUsed ? ` / ${esc(opts.modelUsed)}` : ''}</span>`
            : '';

        containerEl.innerHTML = `
            <div class="pb-fw-root" data-pb-surface="${esc(opts.sourceSurface || 'pm_search')}">
                ${badgesHtml}
                <div class="pb-fw-actions-row">
                    <div class="pb-fw-btn-group">
                        ${helpfulBtnHtml}
                        <button type="button" class="btn btn-secondary btn-sm" data-pb-fw-action="open-correction">
                            <i class="fa-regular fa-thumbs-down" aria-hidden="true"></i>
                            ${esc(reportBtnLabel)}
                        </button>
                    </div>
                    ${metaHint}
                </div>
            </div>
        `;
    };

    const onClick = async (e) => {
        const actionBtn = e.target?.closest?.('[data-pb-fw-action]');
        if (!actionBtn || !containerEl.contains(actionBtn)) return;
        const action = actionBtn.getAttribute('data-pb-fw-action');

        if (action === 'open-correction') {
            openFeedbackModal(opts);
            return;
        }

        if (action === 'rate-helpful') {
            if (PBWorkbench.isPortalOnly()) return;
            const rateable = appliedRules.filter(r => Boolean(r.rule_id));
            if (rateable.length === 0) {
                ratedHelpful = true;
                render();
                PBWorkbench.showToast('Đã ghi nhận đánh giá hữu ích.', 'success', 2600);
                return;
            }
            ratingBusy = true;
            render();
            try {
                const res = await rateAppliedRules(rateable, 'helpful', opts);
                ratedHelpful = true;
                PBWorkbench.showToast(
                    `Đã xác nhận hữu ích cho ${rateable.map(r => r.rule_code).join(', ')}.`,
                    'success',
                    3000
                );
                if (typeof opts.onRuleRated === 'function') {
                    opts.onRuleRated(res);
                }
            } catch (err) {
                PBWorkbench.showToast(err?.message || 'Không thể đánh giá quy tắc.', 'error');
            } finally {
                ratingBusy = false;
                render();
            }
        }
    };

    if (containerEl._pbFwClickHandler) {
        containerEl.removeEventListener('click', containerEl._pbFwClickHandler);
    }
    containerEl._pbFwClickHandler = onClick;
    containerEl.addEventListener('click', onClick);

    if (containerEl._pbFwUnsubAccount) {
        containerEl._pbFwUnsubAccount();
    }
    containerEl._pbFwUnsubAccount = PBWorkbench.subscribeAccount(() => {
        render();
    });

    render();

    return {
        refresh: render,
        destroy() {
            containerEl.removeEventListener('click', onClick);
            if (containerEl._pbFwUnsubAccount) {
                containerEl._pbFwUnsubAccount();
                containerEl._pbFwUnsubAccount = null;
            }
            containerEl.innerHTML = '';
        }
    };
}

const PBFeedbackWidget = {
    mountFeedbackWidget,
    renderAttributionBadges,
    openFeedbackModal,
    openRuleLineagePopover
};

if (typeof window !== 'undefined') {
    window.PBFeedbackWidget = PBFeedbackWidget;
}
if (typeof globalThis !== 'undefined') {
    globalThis.PBFeedbackWidget = PBFeedbackWidget;
}

export default PBFeedbackWidget;
