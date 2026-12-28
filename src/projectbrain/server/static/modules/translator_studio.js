/**
 * ProjectBrain — Air-Gapped Translation Studio (`translator_studio.js`)
 *
 * Host section: `#translationStudioTab` (route `/app/translate`).
 * Exports `window.PBTranslatorStudio = { init, onActivate, translateText, switchSubTab, refreshHistory }`.
 *
 * Implements 4 responsive sub-tabs:
 *   1. Text Translation (SSE Streaming via `POST /translate/stream` with AbortController & `POST /translate` fallback)
 *   2. File Translation (Format-preserving `.docx`, `.xlsx`, `.md`, `.txt`, `.csv`, `.pdf`, `.pptx` via `POST /translate/file`)
 *   3. DMS Document Translation (ACL-enforced `POST /translate/dms-doc` with optional linked version save)
 *   4. Glossary & History (Project Glossary CRUD + CSV/JSON import/export + Translation Jobs history & download)
 *
 * Security & Air-Gap invariants:
 *   - Zero inline `on*=` HTML attributes (all listeners attached via `addEventListener`)
 *   - Zero external URLs or CDN references
 *   - Zero decorative CSS keyframes or CSS transitions/animations
 *   - All user/server strings escaped via `PBWorkbench.escapeHTML`
 */

import { PBWorkbench } from './workbench_bridge.js';

const HOST_ID = 'translationStudioTab';
const STYLE_ID = 'pbTranslatorStudioStyles';
const MAX_TEXT_CHARS = 200000;

const SOURCE_LANG_OPTIONS = [
    { value: 'auto', vi: 'Tự nhận diện (Auto)', en: 'Auto-detect' },
    { value: 'vi', vi: 'Tiếng Việt (vi)', en: 'Vietnamese (vi)' },
    { value: 'en', vi: 'Tiếng Anh (en)', en: 'English (en)' },
    { value: 'ja', vi: 'Tiếng Nhật (ja)', en: 'Japanese (ja)' },
    { value: 'ko', vi: 'Tiếng Hàn (ko)', en: 'Korean (ko)' },
    { value: 'zh', vi: 'Tiếng Trung (zh)', en: 'Chinese (zh)' }
];

const TARGET_LANG_OPTIONS = SOURCE_LANG_OPTIONS.filter((opt) => opt.value !== 'auto');

const TONE_OPTIONS = [
    { value: 'technical_spec', vi: 'Đặc tả kỹ thuật', en: 'Technical Spec' },
    { value: 'business_pm', vi: 'Kinh doanh / PM', en: 'Business / PM' },
    { value: 'qa_testcase', vi: 'QC / Test Case', en: 'QA / Test Case' },
    { value: 'natural_general', vi: 'Tự nhiên / Tổng quát', en: 'Natural / General' }
];

const DOMAIN_ROLE_OPTIONS = [
    { value: 'general', vi: 'Tổng quát (General)', en: 'General' },
    { value: 'technical_spec', vi: 'Đặc tả kỹ thuật', en: 'Technical Spec' },
    { value: 'business_pm', vi: 'Kinh doanh / PM', en: 'Business / PM' },
    { value: 'qa_testcase', vi: 'QC / Test Case', en: 'QA / Test Case' }
];

const OUTPUT_MODE_OPTIONS = [
    { value: 'replace', vi: 'Thay thế nguyên bản (Replace)', en: 'Replace In-Place' },
    { value: 'bilingual_side_by_side', vi: 'Song ngữ (Bilingual)', en: 'Bilingual Side-by-Side' },
    { value: 'markdown', vi: 'Xuất Markdown (.md)', en: 'Markdown Output (.md)' }
];

const ALLOWED_FILE_EXTENSIONS = ['.docx', '.xlsx', '.md', '.txt', '.csv', '.pdf', '.pptx'];
const ALLOWED_FILE_INPUT_EXTENSIONS = [...ALLOWED_FILE_EXTENSIONS, '.zip'];
const VALID_SUB_TABS = new Set(['text', 'file', 'dms', 'glossary']);
const BG_JOB_POLL_INTERVAL_MS = 1200;
const MAX_DISPLAY_BG_JOBS = 6;
const TERMINAL_BG_JOB_STATUSES = new Set(['completed', 'failed', 'cancelled']);
const FILE_BG_INPUT_TYPES = new Set(['file', 'batch']);
const DMS_BG_INPUT_TYPES = new Set(['dms_doc', 'dms_delta']);

function fallbackEscapeHTML(val) {
    if (val === null || val === undefined) return '';
    return String(val).replace(/[&<>'"]/g, (ch) => ({
        '&': '&amp;',
        '<': '&lt;',
        '>': '&gt;',
        "'": '&#39;',
        '"': '&quot;'
    }[ch] || ch));
}

function esc(val) {
    if (PBWorkbench && typeof PBWorkbench.escapeHTML === 'function') {
        return PBWorkbench.escapeHTML(val);
    }
    return fallbackEscapeHTML(val);
}

function getLocale() {
    try {
        if (typeof window !== 'undefined') {
            if (window.PBI18n && typeof window.PBI18n.getLocale === 'function') {
                return String(window.PBI18n.getLocale() || 'vi').toLowerCase();
            }
            if (window.PB_I18N && typeof window.PB_I18N.getLocale === 'function') {
                return String(window.PB_I18N.getLocale() || 'vi').toLowerCase();
            }
        }
        if (typeof localStorage !== 'undefined') {
            const stored = localStorage.getItem('pb_locale');
            if (stored) return String(stored).toLowerCase();
        }
    } catch (_) {
        // Ignore storage read errors
    }
    return 'vi';
}

function t(vi, en) {
    return getLocale().startsWith('en') ? en : vi;
}

function apiFetch(url, options = {}) {
    if (PBWorkbench && typeof PBWorkbench.apiFetch === 'function') {
        return PBWorkbench.apiFetch(url, options);
    }
    if (typeof window !== 'undefined' && typeof window.authFetch === 'function') {
        return window.authFetch(url, options);
    }
    return fetch(url, { credentials: 'same-origin', ...options });
}

function showToast(msg, type = 'info', durationMs = 4000) {
    if (PBWorkbench && typeof PBWorkbench.showToast === 'function') {
        PBWorkbench.showToast(msg, type, durationMs);
    }
}

async function extractErrorMessage(res, fallback = 'Request failed') {
    let msg = fallback;
    try {
        const cloned = typeof res?.clone === 'function' ? res.clone() : res;
        const data = await cloned.json();
        const cid = data?.correlation_id ? ` [ref: ${data.correlation_id}]` : '';
        if (Array.isArray(data?.detail)) {
            msg = data.detail.map((item) => item?.msg || String(item)).join('; ') + cid;
        } else if (data?.detail && typeof data.detail === 'object') {
            msg = String(data.detail.message || data.detail.error || JSON.stringify(data.detail)) + cid;
        } else if (data?.detail) {
            msg = String(data.detail) + cid;
        } else if (data?.message) {
            msg = String(data.message) + cid;
        } else if (data?.error) {
            msg = String(data.error) + cid;
        }
    } catch (_) {
        if (res && res.status) {
            msg = `${fallback} (HTTP ${res.status})`;
        }
    }
    if (res && res.status === 429) {
        const retryAfter = res.headers?.get('Retry-After');
        if (retryAfter) {
            msg += ` (${t(`Thử lại sau ${retryAfter}s`, `Retry after ${retryAfter}s`)})`;
        }
    }
    return msg;
}

async function apiJson(url, options = {}) {
    const res = await apiFetch(url, options);
    if (!res.ok) {
        const message = await extractErrorMessage(res, `HTTP ${res.status}`);
        const err = new Error(message);
        err.status = res.status;
        err.response = res;
        throw err;
    }
    if (res.status === 204) return null;
    return res.json();
}

async function apiJsonWithStatus(url, options = {}) {
    const res = await apiFetch(url, options);
    if (!res.ok) {
        const message = await extractErrorMessage(res, `HTTP ${res.status}`);
        const err = new Error(message);
        err.status = res.status;
        err.response = res;
        throw err;
    }
    const data = res.status === 204 ? null : await res.json();
    return { status: res.status, data };
}

function isWriteRestricted() {
    if (!PBWorkbench || typeof PBWorkbench.getAccount !== 'function') return false;
    const acct = PBWorkbench.getAccount();
    if (!acct) return false;
    const role = String(acct.role || '').trim().toLowerCase();
    if (role === 'admin') return false;
    const persona = String(acct.active_persona || acct.primary_persona || '').trim().toLowerCase();
    const membershipRole = String(acct.project_membership_role || '').trim().toLowerCase();
    if (['auditor', 'trainee', 'client'].includes(persona)) return true;
    if (['kb_reader', 'doc_reader'].includes(membershipRole)) return true;
    if (typeof PBWorkbench.hasCapability === 'function' && !PBWorkbench.hasCapability('doc:write')) {
        return true;
    }
    return false;
}

function isJobSaveRestricted() {
    if (!PBWorkbench || typeof PBWorkbench.getAccount !== 'function') return false;
    const acct = PBWorkbench.getAccount();
    if (!acct) return false;
    const role = String(acct.role || '').trim().toLowerCase();
    if (role === 'admin') return false;
    const persona = String(acct.active_persona || acct.primary_persona || '').trim().toLowerCase();
    const membershipRole = String(acct.project_membership_role || '').trim().toLowerCase();
    return ['auditor', 'trainee', 'client'].includes(persona)
        || ['kb_reader', 'doc_reader'].includes(membershipRole);
}

function formatBytes(bytes) {
    const num = Number(bytes);
    if (!Number.isFinite(num) || num <= 0) return '0 B';
    if (num < 1024) return `${num} B`;
    if (num < 1024 * 1024) return `${(num / 1024).toFixed(1)} KB`;
    return `${(num / (1024 * 1024)).toFixed(2)} MB`;
}

function formatTimestamp(ms) {
    const n = Number(ms);
    if (!Number.isFinite(n) || n <= 0) return '—';
    try {
        const d = new Date(n);
        return d.toLocaleString(getLocale().startsWith('en') ? 'en-US' : 'vi-VN', {
            year: 'numeric',
            month: '2-digit',
            day: '2-digit',
            hour: '2-digit',
            minute: '2-digit'
        });
    } catch (_) {
        return String(n);
    }
}

function formatWarningLabel(code) {
    const key = String(code || '').trim();
    const known = {
        pdf_extracted_markdown_mode: t(
            'PDF được trích xuất sang chế độ Markdown có cấu trúc (không phủ trực tiếp lên layout ảnh PDF).',
            'PDF text was extracted into structured Markdown mode (visual PDF overlay is not applied).'
        ),
        pdf_no_extractable_text_ocr_required: t(
            'PDF không có văn bản có thể trích xuất (có thể là PDF dạng ảnh scan — cần OCR trước).',
            'PDF contains no extractable text (possibly scanned image-only PDF — OCR required).'
        ),
        offline_glossary_fallback: t(
            'Chế độ ngoại tuyến: chỉ áp dụng từ điển thuật ngữ (glossary) cục bộ.',
            'Offline mode: local glossary substitution only.'
        ),
        partial_llm_failure_chunks: t(
            'Một số đoạn gặp lỗi LLM và đã tự động chuyển sang chế độ từ điển cục bộ.',
            'Some chunks failed LLM translation and fell back to local offline glossary mode.'
        ),
        placeholder_restore_fallback: t(
            'Một số token bảo vệ không được giữ nguyên; hệ thống đã giữ bản gốc an toàn cho đoạn đó.',
            'Some protected tokens were altered; original chunk text was preserved safely.'
        )
    };
    return known[key] ? `${known[key]} (${key})` : key;
}

function isOfflineResult(res) {
    if (!res || typeof res !== 'object') return false;
    return Boolean(res.is_partial_offline)
        || String(res.provider_used || '').toLowerCase() === 'local_offline_glossary';
}

function renderOfflineBannerHtml(res) {
    if (!isOfflineResult(res)) return '';
    const reason = res?.fallback_reason ? ` (${esc(res.fallback_reason)})` : '';
    const isPartial = String(res?.status || '').toLowerCase() === 'partial';
    const heading = isPartial
        ? t('Dịch một phần ở chế độ ngoại tuyến (local_offline_glossary)', 'Partial Offline Translation (local_offline_glossary)')
        : t('Chế độ ngoại tuyến — Chỉ áp dụng Từ điển Thuật ngữ (local_offline_glossary)', 'Offline Fallback Mode — Local Glossary Only (local_offline_glossary)');
    const detail = isPartial
        ? t(
            'LLM bị gián đoạn giữa chừng. Các đoạn còn lại đã áp dụng từ điển thuật ngữ cục bộ và giữ nguyên cấu trúc/mã nguồn để tránh mất dữ liệu.',
            'The LLM provider failed mid-stream. Remaining chunks used deterministic local glossary substitution while keeping code, URLs, and structure intact.'
        )
        : t(
            'Hiện không có LLM khả dụng trong môi trường air-gap. Kết quả dưới đây chỉ thay thế các thuật ngữ trong Project Glossary và giữ nguyên định dạng, công thức, URL, khối mã nguồn và thuật ngữ DNT (không phải bản dịch AI đầy đủ).',
            'No LLM provider is currently reachable. The output below applies deterministic Project Glossary substitutions while preserving formatting, formulas, URLs, code blocks, and DNT terms (not a full neural translation).'
        );
    return `
        <div class="trs-banner trs-banner-warn" role="status">
            <div class="trs-banner-icon"><i class="fa-solid fa-triangle-exclamation" aria-hidden="true"></i></div>
            <div class="trs-banner-body">
                <strong>${esc(heading)}${reason}</strong>
                <p>${esc(detail)}</p>
            </div>
        </div>
    `;
}

function getGlossaryCompliance(res) {
    if (!res || typeof res !== 'object') {
        return {
            hasData: false,
            hasMatched: false,
            hasApplied: false,
            matched: 0,
            applied: 0,
            repaired: 0,
            missed: [],
            details: []
        };
    }
    const missed = Array.isArray(res.glossary_terms_missed)
        ? res.glossary_terms_missed.filter((item) => item && typeof item === 'object')
        : [];
    const details = Array.isArray(res.glossary_applied_details)
        ? res.glossary_applied_details.filter((item) => item && typeof item === 'object')
        : [];
    const hasMatched = res.glossary_terms_matched !== undefined
        && res.glossary_terms_matched !== null
        && Number.isFinite(Number(res.glossary_terms_matched));
    const hasApplied = res.glossary_terms_applied !== undefined
        && res.glossary_terms_applied !== null
        && Number.isFinite(Number(res.glossary_terms_applied));
    const applied = hasApplied ? Math.max(0, Number(res.glossary_terms_applied)) : 0;
    const repaired = Number.isFinite(Number(res.glossary_terms_repaired))
        ? Math.max(0, Number(res.glossary_terms_repaired))
        : 0;
    let matched = hasMatched ? Math.max(0, Number(res.glossary_terms_matched)) : 0;
    if (!hasMatched) {
        if (details.length > 0) {
            matched = details.length;
        } else if (missed.length > 0) {
            matched = applied + missed.length;
        } else {
            matched = applied;
        }
    }
    return {
        hasData: hasMatched || hasApplied || details.length > 0 || missed.length > 0,
        hasMatched,
        hasApplied,
        matched,
        applied,
        repaired,
        missed,
        details
    };
}

function formatGlossaryStatusMeta(rawStatus) {
    const st = String(rawStatus || '').trim().toLowerCase();
    if (st === 'dnt' || st === 'do_not_translate' || st === 'locked') {
        return {
            key: 'dnt',
            badgeCls: 'trs-badge-dnt',
            chipCls: 'is-dnt',
            label: 'DNT'
        };
    }
    if (st === 'repaired' || st === 'auto_repaired' || st === 'fixed') {
        return {
            key: 'repaired',
            badgeCls: 'trs-badge-info',
            chipCls: 'is-repaired',
            label: t('Tự sửa', 'Repaired')
        };
    }
    if (st === 'missed' || st === 'unmatched' || st === 'missing' || st === 'failed') {
        return {
            key: 'missed',
            badgeCls: 'trs-badge-warn',
            chipCls: 'is-missed',
            label: t('Chưa khớp', 'Missed')
        };
    }
    if (st === 'applied' || st === 'enforced' || st === 'ok' || st === 'matched') {
        return {
            key: 'applied',
            badgeCls: 'trs-badge-ok',
            chipCls: 'is-applied',
            label: t('Đã áp dụng', 'Applied')
        };
    }
    return {
        key: st || 'applied',
        badgeCls: '',
        chipCls: '',
        label: rawStatus ? String(rawStatus) : t('Đã áp dụng', 'Applied')
    };
}

function renderGlossaryComplianceBadgeHtml(res, { streaming = false } = {}) {
    const c = getGlossaryCompliance(res);
    if (streaming && !c.hasApplied) {
        if (c.matched > 0) {
            return `<span class="trs-badge trs-badge-info" data-trs-glossary-badge="streaming">${esc(t(`Glossary: ${c.matched} khớp`, `Glossary: ${c.matched} matched`))}</span>`;
        }
        return `<span class="trs-badge" data-trs-glossary-badge="none">${esc(t('Glossary: 0', 'Glossary: 0'))}</span>`;
    }

    if (c.matched === 0 && c.applied === 0 && c.missed.length === 0) {
        return `<span class="trs-badge" data-trs-glossary-badge="none">${esc(t('Glossary: 0', 'Glossary: 0'))}</span>`;
    }

    const missedCount = c.missed.length > 0
        ? c.missed.length
        : (c.hasMatched && c.applied < c.matched ? Math.max(0, c.matched - c.applied) : 0);
    const denom = Math.max(c.matched, c.applied + missedCount);
    const repairSuffix = c.repaired > 0
        ? t(` (+${c.repaired} tự sửa)`, ` (+${c.repaired} repaired)`)
        : '';

    if (missedCount > 0) {
        const warnText = t(
            `Glossary: ${c.applied}/${denom} (${missedCount} chưa khớp)${repairSuffix}`,
            `Glossary: ${c.applied}/${denom} (${missedCount} missed)${repairSuffix}`
        );
        return `
            <span class="trs-badge trs-badge-warn" data-trs-glossary-badge="warn">
                <i class="fa-solid fa-triangle-exclamation" aria-hidden="true"></i>
                ${esc(warnText)}
            </span>
        `;
    }

    if (c.hasMatched || c.details.length > 0) {
        const okText = t(
            `Glossary: ${c.applied}/${denom} áp dụng${repairSuffix}`,
            `Glossary: ${c.applied}/${denom} applied${repairSuffix}`
        );
        return `
            <span class="trs-badge trs-badge-ok" data-trs-glossary-badge="ok">
                <i class="fa-solid fa-check" aria-hidden="true"></i>
                ${esc(okText)}
            </span>
        `;
    }

    const legacyText = t(
        `Glossary: ${c.applied} áp dụng${repairSuffix}`,
        `Glossary: ${c.applied} applied${repairSuffix}`
    );
    return `
        <span class="trs-badge trs-badge-ok" data-trs-glossary-badge="ok">
            <i class="fa-solid fa-check" aria-hidden="true"></i>
            ${esc(legacyText)}
        </span>
    `;
}

function renderGlossaryComplianceDetailsHtml(res) {
    const c = getGlossaryCompliance(res);
    const items = c.details.length > 0
        ? c.details
        : c.missed.map((m) => ({
            source_term: m.source_term || '',
            target_term: m.target_term || '',
            status: 'missed'
        }));
    if (!items.length) return '';

    const missedCount = c.missed.length > 0
        ? c.missed.length
        : items.filter((it) => formatGlossaryStatusMeta(it.status).key === 'missed').length;
    const appliedCount = c.hasApplied
        ? c.applied
        : items.filter((it) => formatGlossaryStatusMeta(it.status).key !== 'missed').length;
    const denom = Math.max(c.matched, items.length, appliedCount + missedCount);
    const repairedSuffix = c.repaired > 0
        ? t(`, +${c.repaired} tự sửa`, `, +${c.repaired} repaired`)
        : '';
    const missedSuffix = missedCount > 0
        ? t(`, ${missedCount} chưa khớp`, `, ${missedCount} missed`)
        : '';
    const summaryText = t(
        `Chi tiết tuân thủ Glossary (${appliedCount}/${denom} áp dụng${repairedSuffix}${missedSuffix})`,
        `Glossary Compliance Details (${appliedCount}/${denom} applied${repairedSuffix}${missedSuffix})`
    );

    return `
        <details class="trs-glossary-compliance${missedCount > 0 ? ' has-missed' : ''}">
            <summary>${esc(summaryText)}</summary>
            <div class="trs-glossary-compliance-list">
                ${items.map((item) => {
                    const meta = formatGlossaryStatusMeta(item.status);
                    const srcTerm = String(item.source_term || '').trim();
                    const tgtTerm = String(item.target_term || '').trim();
                    const pairHtml = meta.key === 'dnt' && (!tgtTerm || tgtTerm === srcTerm)
                        ? `<strong>${esc(srcTerm)}</strong>`
                        : `<strong>${esc(srcTerm)}</strong> &rarr; <span>${esc(tgtTerm)}</span>`;
                    return `
                        <span class="trs-glossary-chip ${esc(meta.chipCls)}">
                            <span class="trs-badge ${esc(meta.badgeCls)}">${esc(meta.label)}</span>
                            <span class="trs-glossary-chip-pair">${pairHtml}</span>
                        </span>
                    `;
                }).join('')}
            </div>
        </details>
    `;
}

function renderWarningsHtml(warnings) {
    const list = Array.isArray(warnings) ? warnings.filter(Boolean) : [];
    if (!list.length) return '';
    return `
        <div class="trs-warnings" role="status">
            <div class="trs-warnings-title">
                <i class="fa-solid fa-circle-info" aria-hidden="true"></i>
                ${esc(t('Cảnh báo & Lưu ý', 'Warnings & Notes'))} (${list.length})
            </div>
            <ul class="trs-warnings-list">
                ${list.map((w) => `<li>${esc(formatWarningLabel(w))}</li>`).join('')}
            </ul>
        </div>
    `;
}

function renderLangOptions(options, selected) {
    const sel = String(selected || '');
    return options.map((opt) => (
        `<option value="${esc(opt.value)}"${opt.value === sel ? ' selected' : ''}>${esc(t(opt.vi, opt.en))}</option>`
    )).join('');
}

function renderSelectOptions(options, selected) {
    const sel = String(selected || '');
    return options.map((opt) => (
        `<option value="${esc(opt.value)}"${opt.value === sel ? ' selected' : ''}>${esc(t(opt.vi, opt.en))}</option>`
    )).join('');
}

function parseContentDispositionFilename(headerVal, fallback) {
    const raw = String(headerVal || '');
    const utfMatch = raw.match(/filename\*=UTF-8''([^;\n]+)/i);
    if (utfMatch && utfMatch[1]) {
        try {
            return decodeURIComponent(utfMatch[1].trim());
        } catch (_) {
            // Fall through
        }
    }
    const quotedMatch = raw.match(/filename="([^"]+)"/i);
    if (quotedMatch && quotedMatch[1]) return quotedMatch[1].trim();
    const bareMatch = raw.match(/filename=([^;\n]+)/i);
    if (bareMatch && bareMatch[1]) return bareMatch[1].trim();
    return fallback;
}

function triggerBlobDownload(blob, filename) {
    if (typeof document === 'undefined' || typeof URL === 'undefined') return;
    const objUrl = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = objUrl;
    link.download = filename || 'download';
    link.rel = 'noopener';
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(() => {
        try {
            URL.revokeObjectURL(objUrl);
        } catch (_) {
            // Ignore revoke error
        }
    }, 1000);
}

async function authenticatedDownload(url, fallbackFilename) {
    const res = await apiFetch(url, { method: 'GET' });
    if (!res.ok) {
        const message = await extractErrorMessage(res, t('Không thể tải tệp xuống', 'Download failed'));
        throw new Error(message);
    }
    const blob = await res.blob();
    const filename = parseContentDispositionFilename(
        res.headers?.get('content-disposition'),
        fallbackFilename
    );
    triggerBlobDownload(blob, filename);
    return filename;
}

function buildJobDownloadUrl(jobId, projectId) {
    return `/translate/jobs/${encodeURIComponent(jobId)}/download?project_id=${encodeURIComponent(projectId)}`;
}

/**
 * Consume an SSE POST response (`meta`, `delta`, `done`, `error`).
 * Returns `{ fallback: true }` when endpoint returns 404/405 or ReadableStream is unavailable.
 */
async function consumeSsePost(url, payload, { signal, onMeta, onDelta, onDone, onError } = {}) {
    const extraAuth = (PBWorkbench && typeof PBWorkbench.getAuthHeaders === 'function')
        ? (PBWorkbench.getAuthHeaders() || {})
        : {};
    const headers = {
        'Content-Type': 'application/json',
        'Accept': 'text/event-stream',
        ...extraAuth
    };

    const res = await apiFetch(url, {
        method: 'POST',
        headers,
        body: JSON.stringify(payload),
        signal
    });

    if (res.status === 404 || res.status === 405) {
        return { fallback: true, status: res.status };
    }

    if (!res.ok) {
        const message = await extractErrorMessage(res, `HTTP ${res.status}`);
        const err = new Error(message);
        err.status = res.status;
        throw err;
    }

    const contentType = String(res.headers?.get('content-type') || '').toLowerCase();
    if (contentType.includes('application/json')) {
        const jsonData = await res.json();
        if (typeof onDone === 'function') onDone(jsonData);
        return { fallback: false, done: true, data: jsonData };
    }

    if (!res.body || typeof res.body.getReader !== 'function') {
        return { fallback: true, status: res.status };
    }

    const reader = res.body.getReader();
    const decoder = new TextDecoder('utf-8');
    let buffer = '';
    let currentEvent = 'message';
    let dataLines = [];
    let sawDone = false;

    const dispatchEvent = (evtName, rawData) => {
        let parsed = null;
        try {
            parsed = JSON.parse(rawData);
        } catch (_) {
            parsed = { text: rawData };
        }
        if (evtName === 'meta') {
            if (typeof onMeta === 'function') onMeta(parsed);
        } else if (evtName === 'delta') {
            if (typeof onDelta === 'function') onDelta(parsed);
        } else if (evtName === 'done') {
            sawDone = true;
            if (typeof onDone === 'function') onDone(parsed);
        } else if (evtName === 'error') {
            if (typeof onError === 'function') onError(parsed);
            const detail = parsed?.message || parsed?.detail || parsed?.error || t('Lỗi luồng dịch thuật', 'Translation stream error');
            const sseErr = new Error(String(detail));
            sseErr.ssePayload = parsed;
            throw sseErr;
        }
    };

    const processLine = (rawLine) => {
        const line = rawLine.endsWith('\r') ? rawLine.slice(0, -1) : rawLine;
        if (line === '') {
            if (dataLines.length > 0) {
                const rawData = dataLines.join('\n');
                const evtName = currentEvent || 'message';
                dataLines = [];
                currentEvent = 'message';
                dispatchEvent(evtName, rawData);
            } else {
                currentEvent = 'message';
            }
            return;
        }
        if (line.startsWith(':')) return;
        const colonIdx = line.indexOf(':');
        const field = colonIdx === -1 ? line : line.slice(0, colonIdx);
        let value = colonIdx === -1 ? '' : line.slice(colonIdx + 1);
        if (value.startsWith(' ')) value = value.slice(1);
        if (field === 'event') {
            currentEvent = value.trim() || 'message';
        } else if (field === 'data') {
            dataLines.push(value);
        }
    };

    try {
        while (true) {
            const { value, done } = await reader.read();
            if (done) break;
            buffer += decoder.decode(value, { stream: true });
            let nlIdx = buffer.indexOf('\n');
            while (nlIdx !== -1) {
                const line = buffer.slice(0, nlIdx);
                buffer = buffer.slice(nlIdx + 1);
                processLine(line);
                nlIdx = buffer.indexOf('\n');
            }
        }
        buffer += decoder.decode();
        if (buffer.length > 0) {
            for (const line of buffer.split('\n')) {
                processLine(line);
            }
        }
        if (dataLines.length > 0) {
            processLine('');
        }
    } finally {
        try {
            reader.releaseLock();
        } catch (_) {
            // Ignore lock release error
        }
    }

    return { fallback: false, done: sawDone };
}

// =========================================================================
// Scoped Fallback CSS (Static, Zero Decorative Animations, Zero External URLs)
// =========================================================================

function injectStyles() {
    if (typeof document === 'undefined' || document.getElementById(STYLE_ID)) return;
    const style = document.createElement('style');
    style.id = STYLE_ID;
    style.textContent = `
        .trs-shell { display: flex; flex-direction: column; gap: 1rem; }
        .trs-header { display: flex; align-items: flex-start; justify-content: space-between; gap: 1rem; flex-wrap: wrap; }
        .trs-header-title { display: flex; align-items: center; gap: 0.6rem; margin: 0; font-size: 1.2rem; }
        .trs-header-sub { margin: 0.25rem 0 0; font-size: 0.85rem; color: var(--text-muted); }
        .trs-header-meta { display: flex; align-items: center; gap: 0.5rem; flex-wrap: wrap; }
        .trs-subnav { display: flex; gap: 0.45rem; flex-wrap: wrap; border-bottom: 1px solid var(--border-subtle); padding-bottom: 0.6rem; }
        .trs-subnav-btn { display: inline-flex; align-items: center; gap: 0.45rem; padding: 0.48rem 0.9rem; border-radius: var(--radius-sm, 6px); border: 1px solid transparent; background: transparent; color: var(--text-muted); font-size: 0.84rem; font-weight: 600; cursor: pointer; }
        .trs-subnav-btn:hover { background: var(--bg-elevated); color: var(--text-primary); }
        .trs-subnav-btn.active { background: var(--brand-tint); color: var(--brand); border-color: var(--brand); }
        .trs-controls-bar { display: flex; align-items: flex-end; gap: 0.75rem; flex-wrap: wrap; }
        .trs-field { display: flex; flex-direction: column; gap: 0.3rem; min-width: 140px; }
        .trs-field-grow { flex: 1 1 220px; }
        .trs-field label { font-size: 0.76rem; font-weight: 600; color: var(--text-muted); }
        .trs-toggles { display: flex; align-items: center; gap: 1rem; flex-wrap: wrap; padding-top: 0.35rem; }
        .trs-toggle-label { display: inline-flex; align-items: center; gap: 0.4rem; font-size: 0.82rem; color: var(--text-primary); cursor: pointer; }
        .trs-split-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 1rem; }
        .trs-pane { display: flex; flex-direction: column; gap: 0.5rem; }
        .trs-pane-head { display: flex; align-items: center; justify-content: space-between; gap: 0.5rem; flex-wrap: wrap; }
        .trs-pane-title { font-size: 0.84rem; font-weight: 700; color: var(--text-primary); }
        .trs-textarea { width: 100%; min-height: 280px; resize: vertical; font-family: inherit; font-size: 0.88rem; line-height: 1.55; padding: 0.75rem; border-radius: var(--radius-sm, 6px); border: 1px solid var(--border-subtle); background: var(--bg-canvas); color: var(--text-primary); }
        .trs-output-box { min-height: 280px; max-height: 520px; overflow-y: auto; padding: 0.85rem; border-radius: var(--radius-sm, 6px); border: 1px solid var(--border-subtle); background: var(--bg-canvas); color: var(--text-primary); font-size: 0.88rem; line-height: 1.6; }
        .trs-output-raw { margin: 0; white-space: pre-wrap; word-break: break-word; font-family: var(--font-mono, monospace); font-size: 0.82rem; line-height: 1.55; }
        .trs-output-empty { color: var(--text-muted); font-style: italic; }
        .trs-meta-strip { display: flex; align-items: center; gap: 0.45rem; flex-wrap: wrap; }
        .trs-badge { display: inline-flex; align-items: center; gap: 0.3rem; padding: 0.18rem 0.55rem; border-radius: 999px; font-size: 0.73rem; font-weight: 600; border: 1px solid var(--border-subtle); background: var(--bg-elevated); color: var(--text-primary); }
        .trs-badge-brand { background: var(--brand-tint); color: var(--brand); border-color: var(--brand); }
        .trs-badge-ok { background: var(--success-tint); color: var(--success); border-color: var(--success); }
        .trs-badge-warn { background: var(--amber-tint); color: var(--amber); border-color: var(--amber); }
        .trs-badge-danger { background: var(--danger-tint); color: var(--danger); border-color: var(--danger); }
        .trs-badge-info { background: var(--info-tint); color: var(--info); border-color: var(--info); }
        .trs-badge-dnt { background: var(--amber-tint); color: var(--amber); border-color: var(--amber); }
        .trs-banner { display: flex; align-items: flex-start; gap: 0.7rem; padding: 0.75rem 0.95rem; border-radius: var(--radius-md, 8px); border: 1px solid var(--border-subtle); background: var(--bg-elevated); font-size: 0.84rem; }
        .trs-banner-icon { font-size: 1rem; padding-top: 0.1rem; }
        .trs-banner-body { flex: 1; min-width: 0; }
        .trs-banner-body p { margin: 0.25rem 0 0; font-size: 0.81rem; color: var(--text-primary); }
        .trs-banner-warn { border-color: var(--amber); background: var(--amber-tint); }
        .trs-banner-danger { border-color: var(--danger); background: var(--danger-tint); }
        .trs-banner-ok { border-color: var(--success); background: var(--success-tint); }
        .trs-banner-info { border-color: var(--info); background: var(--info-tint); }
        .trs-warnings { padding: 0.65rem 0.9rem; border-radius: var(--radius-sm, 6px); border: 1px solid var(--amber); background: var(--amber-tint); font-size: 0.81rem; }
        .trs-warnings-title { font-weight: 700; margin-bottom: 0.3rem; display: flex; align-items: center; gap: 0.4rem; }
        .trs-warnings-list { margin: 0; padding-left: 1.2rem; }
        .trs-dropzone { border: 2px dashed var(--border-strong); border-radius: var(--radius-md, 8px); padding: 1.5rem 1rem; text-align: center; background: var(--bg-canvas); cursor: pointer; display: flex; flex-direction: column; align-items: center; gap: 0.45rem; }
        .trs-dropzone.is-dragover { border-color: var(--brand); background: var(--brand-tint); }
        .trs-dropzone-icon { font-size: 1.7rem; color: var(--brand); }
        .trs-dropzone-file { font-weight: 700; color: var(--text-primary); }
        .trs-dropzone-hint { font-size: 0.78rem; color: var(--text-muted); }
        .trs-table-wrap { overflow-x: auto; border: 1px solid var(--border-subtle); border-radius: var(--radius-sm, 6px); background: var(--bg-surface); }
        .trs-table { width: 100%; border-collapse: collapse; font-size: 0.82rem; }
        .trs-table th, .trs-table td { padding: 0.55rem 0.7rem; text-align: left; border-bottom: 1px solid var(--border-subtle); vertical-align: top; }
        .trs-table th { font-size: 0.72rem; text-transform: uppercase; letter-spacing: 0.04em; color: var(--text-muted); background: var(--bg-elevated); }
        .trs-table tbody tr:last-child td { border-bottom: none; }
        .trs-actions-row { display: flex; align-items: center; gap: 0.5rem; flex-wrap: wrap; }
        .trs-form-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 0.75rem; }
        .trs-preview-box { max-height: 260px; overflow-y: auto; padding: 0.7rem; border: 1px solid var(--border-subtle); border-radius: var(--radius-sm, 6px); background: var(--bg-canvas); font-size: 0.81rem; white-space: pre-wrap; word-break: break-word; }
        .trs-char-counter { font-size: 0.75rem; color: var(--text-muted); }
        .trs-char-counter.is-over { color: var(--danger); font-weight: 700; }
        .trs-section-stack { display: flex; flex-direction: column; gap: 1rem; }
        .trs-hidden-input { display: none; }
        .trs-gl-hint { display: flex; align-items: center; gap: 0.45rem; font-size: 0.78rem; color: var(--text-muted); padding: 0.35rem 0.65rem; border-radius: var(--radius-sm, 6px); background: var(--bg-elevated); border: 1px solid var(--border-subtle); }
        .trs-compact-toggle { display: inline-flex; align-items: center; gap: 0.35rem; padding: 0.24rem 0.55rem; border: 1px solid var(--border-subtle); border-radius: var(--radius-sm, 6px); background: var(--bg-elevated); font-size: 0.78rem; color: var(--text-primary); cursor: pointer; }
        .trs-mode-switch { display: inline-flex; align-items: center; gap: 0.35rem; flex-wrap: wrap; padding: 0.2rem 0.35rem; border-radius: var(--radius-sm, 6px); border: 1px solid var(--border-subtle); background: var(--bg-canvas); }
        .trs-mode-pill { display: inline-flex; align-items: center; gap: 0.35rem; padding: 0.22rem 0.55rem; border-radius: var(--radius-sm, 6px); border: 1px solid transparent; background: transparent; color: var(--text-muted); font-size: 0.78rem; font-weight: 600; cursor: pointer; }
        .trs-mode-pill.is-active { background: var(--brand-tint); color: var(--brand); border-color: var(--brand); }
        .trs-field-span-2 { grid-column: span 2; }
        .trs-file-list { display: flex; flex-direction: column; gap: 0.4rem; }
        .trs-file-item { display: flex; align-items: center; justify-content: space-between; gap: 0.6rem; padding: 0.42rem 0.65rem; border: 1px solid var(--border-subtle); border-radius: var(--radius-sm, 6px); background: var(--bg-elevated); font-size: 0.82rem; }
        .trs-file-item-meta { display: flex; align-items: center; gap: 0.5rem; min-width: 0; flex: 1; }
        .trs-file-item-name { font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
        .trs-extract-card { padding: 0.9rem; border: 1px solid var(--brand); border-radius: var(--radius-md, 8px); background: var(--bg-elevated); display: flex; flex-direction: column; gap: 0.75rem; }
        .trs-extract-ctx { max-width: 260px; font-size: 0.77rem; color: var(--text-muted); word-break: break-word; }
        .trs-inline-input { width: 100%; min-width: 145px; padding: 0.3rem 0.45rem; font-size: 0.8rem; border-radius: var(--radius-sm, 6px); border: 1px solid var(--border-subtle); background: var(--bg-canvas); color: var(--text-primary); }
        .trs-row-err { font-size: 0.74rem; color: var(--danger); margin-top: 0.25rem; }
        .trs-jobs-bar { display: flex; flex-direction: column; gap: 0.55rem; padding: 0.7rem 0.85rem; background: var(--bg-canvas); border: 1px solid var(--border-subtle); border-radius: var(--radius-md, 8px); }
        .trs-jobs-bar[hidden] { display: none; }
        .trs-job-card { display: flex; flex-direction: column; gap: 0.4rem; padding: 0.6rem 0.75rem; background: var(--bg-surface); border: 1px solid var(--border-subtle); border-radius: var(--radius-sm, 6px); }
        .trs-job-card.is-running { border-left: 3px solid var(--brand); }
        .trs-job-card.is-cancelling { border-left: 3px solid var(--amber); }
        .trs-job-card.is-completed { border-left: 3px solid var(--success); }
        .trs-job-card.is-failed { border-left: 3px solid var(--danger); }
        .trs-job-card.is-cancelled { border-left: 3px solid var(--text-muted); }
        .trs-job-head { display: flex; align-items: center; justify-content: space-between; gap: 0.5rem; flex-wrap: wrap; }
        .trs-job-msg { font-size: 0.75rem; color: var(--text-muted); }
        .trs-job-err { font-size: 0.76rem; color: var(--danger); font-weight: 600; }
        .trs-progress-track { width: 100%; height: 8px; background: var(--bg-elevated); border: 1px solid var(--border-subtle); border-radius: 999px; overflow: hidden; }
        .trs-progress-fill { height: 100%; background: var(--brand); border-radius: 999px; }
        .trs-progress-fill.is-cancelling { background: var(--amber); }
        .trs-progress-fill.is-completed { background: var(--success); }
        .trs-progress-fill.is-failed { background: var(--danger); }
        .trs-progress-fill.is-cancelled { background: var(--text-muted); }
        .trs-stale-banner { display: flex; flex-direction: column; gap: 0.65rem; padding: 0.85rem 1rem; border-radius: var(--radius-md, 8px); border: 1px solid var(--amber); border-left: 4px solid var(--amber); background: var(--amber-tint); }
        .trs-stale-list { display: flex; flex-direction: column; gap: 0.45rem; }
        .trs-stale-item { display: flex; align-items: center; justify-content: space-between; gap: 0.65rem; flex-wrap: wrap; padding: 0.5rem 0.7rem; border-radius: var(--radius-sm, 6px); border: 1px solid var(--border-subtle); background: var(--bg-surface); font-size: 0.82rem; }
        .trs-stale-item.is-selected { border-color: var(--brand); background: var(--brand-tint); }
        .trs-stale-lineage { font-size: 0.76rem; color: var(--text-muted); }
        .trs-delta-card { display: flex; flex-direction: column; gap: 0.75rem; padding: 0.9rem 1rem; border-radius: var(--radius-md, 8px); border: 1px solid var(--success); border-left: 4px solid var(--success); background: var(--success-tint); }
        .trs-delta-kpis { display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); gap: 0.6rem; }
        .trs-delta-kpi { padding: 0.55rem 0.75rem; border-radius: var(--radius-sm, 6px); border: 1px solid var(--border-subtle); background: var(--bg-surface); }
        .trs-delta-kpi-label { font-size: 0.7rem; text-transform: uppercase; letter-spacing: 0.04em; color: var(--text-muted); font-weight: 600; }
        .trs-delta-kpi-val { font-size: 1.15rem; font-weight: 800; color: var(--text-primary); margin-top: 0.15rem; }
        .trs-delta-kpi-sub { font-size: 0.72rem; color: var(--text-muted); margin-top: 0.1rem; }
        .trs-glossary-compliance { border: 1px solid var(--border-subtle); border-radius: var(--radius-sm, 6px); background: var(--bg-elevated); padding: 0.45rem 0.7rem; font-size: 0.8rem; }
        .trs-glossary-compliance.has-missed { border-color: var(--amber); background: var(--amber-tint); }
        .trs-glossary-compliance summary { cursor: pointer; font-weight: 600; color: var(--text-primary); }
        .trs-glossary-compliance-list { display: flex; flex-wrap: wrap; gap: 0.4rem; margin-top: 0.5rem; padding-top: 0.45rem; border-top: 1px solid var(--border-subtle); }
        .trs-glossary-chip { display: inline-flex; align-items: center; gap: 0.35rem; padding: 0.22rem 0.5rem; border-radius: var(--radius-sm, 6px); border: 1px solid var(--border-subtle); background: var(--bg-surface); font-size: 0.76rem; color: var(--text-primary); max-width: 100%; }
        .trs-glossary-chip.is-missed { border-color: var(--amber); }
        .trs-glossary-chip.is-repaired { border-color: var(--info); }
        .trs-glossary-chip.is-applied { border-color: var(--success); }
        .trs-glossary-chip.is-dnt { border-color: var(--amber); }
        .trs-glossary-chip-pair { word-break: break-word; }
        @media (max-width: 960px) {
            .trs-split-grid, .trs-form-grid { grid-template-columns: 1fr; }
            .trs-field-span-2 { grid-column: auto; }
        }
    `;
    document.head.appendChild(style);
}

// =========================================================================
// Module State
// =========================================================================

let hostContainer = null;
let initialized = false;
let contextDirty = false;
let localeListenerBound = false;
let bgPollInFlight = false;
let lifecycleCleanupBound = false;

const state = {
    projectId: 'default',
    sourceId: '',
    branch: 'main',
    activeSubTab: 'text', // text | file | dms | glossary

    // Background translation jobs (`trbg_*`)
    activeBgJobs: [],
    dismissedBgJobIds: new Set(),
    bgPollTimer: null,

    // Sub-tab 1: Text Translation (SSE Streaming)
    text: {
        sourceText: '',
        translatedText: '',
        sourceLang: 'auto',
        targetLang: 'vi',
        tonePreset: 'technical_spec',
        useGlossary: true,
        preserveMarkdown: true,
        saveJob: false,
        viewMode: 'rendered', // rendered | raw
        streaming: false,
        stoppedByUser: false,
        chunkIndex: 0,
        totalChunks: 0,
        abortController: null,
        error: '',
        meta: null,
        result: null
    },

    // Sub-tab 2: File Translation
    file: {
        selectedFile: null,
        selectedFiles: [],
        sourceLang: 'auto',
        targetLang: 'vi',
        tonePreset: 'technical_spec',
        outputMode: 'replace',
        useGlossary: true,
        translateHeaders: true,
        saveJob: true,
        background: true,
        loading: false,
        downloading: false,
        error: '',
        result: null
    },

    // Sub-tab 3: DMS Document Translation
    dms: {
        docs: [],
        docsLoading: false,
        docsError: '',
        staleDocs: [],
        staleDocMap: new Map(),
        staleLoading: false,
        docFilter: '',
        docKey: '',
        versions: [],
        versionsLoading: false,
        version: 'latest',
        sourceLang: 'auto',
        targetLang: 'vi',
        tonePreset: 'technical_spec',
        useGlossary: true,
        saveAsDoc: false,
        background: true,
        targetDocKey: '',
        targetTitle: '',
        targetFolderPath: '',
        viewMode: 'rendered', // rendered | raw
        loading: false,
        downloading: false,
        deltaRunningDocKey: '',
        deltaResult: null,
        error: '',
        errorStatus: 0,
        result: null
    },

    // Sub-tab 4: Glossary & History
    glossary: {
        terms: [],
        loading: false,
        error: '',
        filterQ: '',
        filterSourceLang: '',
        filterTargetLang: '',
        filterDomainRole: '',
        showForm: false,
        editingId: null,
        saving: false,
        importing: false,
        importBidirectional: true,
        importSummary: null,
        quickMultiMode: false,
        autoExtract: {
            open: false,
            loading: false,
            approving: false,
            approvingIdx: null,
            useLlm: false,
            error: '',
            docsScanned: 0,
            docKeysScanned: [],
            skippedUnauthorized: 0,
            existingSkipped: 0,
            providerUsed: '',
            modelUsed: '',
            warnings: [],
            candidates: []
        },
        form: {
            source_term: '',
            target_term: '',
            source_lang: 'auto',
            target_lang: 'vi',
            domain_role: 'general',
            do_not_translate: false,
            case_sensitive: false,
            context_note: ''
        },
        multiForm: {
            ja_term: '',
            vi_term: '',
            en_term: '',
            domain_role: 'general',
            context_note: '',
            do_not_translate: false,
            case_sensitive: false,
            bidirectional: true
        }
    },

    history: {
        jobs: [],
        loading: false,
        error: '',
        filterInputType: '',
        filterTargetLang: '',
        expandedJobId: null,
        downloadingJobId: null
    }
};

function getHost() {
    if (hostContainer && typeof document !== 'undefined' && document.contains(hostContainer)) {
        return hostContainer;
    }
    if (typeof document !== 'undefined') {
        hostContainer = document.getElementById(HOST_ID);
    }
    return hostContainer;
}

function isTabActive() {
    const el = getHost();
    return Boolean(el && el.classList.contains('active'));
}

function isHostVisible() {
    const el = getHost();
    if (!el || !el.isConnected || !el.classList.contains('active')) return false;
    if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return false;
    return true;
}

function isUserTypingInHost() {
    const host = getHost();
    if (!host || typeof document === 'undefined') return false;
    const active = document.activeElement;
    if (!active || !host.contains(active)) return false;
    const tag = String(active.tagName || '').toUpperCase();
    return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT';
}

// =========================================================================
// Background Translation Jobs Manager (`trbg_*` — Visibility-Aware Polling)
// =========================================================================

function getBgJobId(job) {
    return String(job?.bg_job_id || job?.job_id || '').trim();
}

function isBgAcceptedResponse(status, data) {
    if (status === 202) return true;
    if (!data || typeof data !== 'object') return false;
    const rawId = String(data.bg_job_id || data.job_id || '');
    return Boolean(data.bg_job_id) || rawId.startsWith('trbg_');
}

function hasInFlightBgJobs() {
    return (state.activeBgJobs || []).some(
        (j) => j && !TERMINAL_BG_JOB_STATUSES.has(String(j.status || '').toLowerCase())
    );
}

function hasInFlightBgJobsForScope(scope) {
    const types = scope === 'dms' ? DMS_BG_INPUT_TYPES : FILE_BG_INPUT_TYPES;
    return (state.activeBgJobs || []).some(
        (j) => j && types.has(String(j.input_type || '').toLowerCase())
            && !TERMINAL_BG_JOB_STATUSES.has(String(j.status || '').toLowerCase())
    );
}

function isDeltaBgRunningForDoc(docKey) {
    const dk = String(docKey || '').trim();
    if (!dk) return false;
    return (state.activeBgJobs || []).some(
        (j) => j
            && String(j.input_type || '').toLowerCase() === 'dms_delta'
            && String(j.filename || '').trim() === dk
            && !TERMINAL_BG_JOB_STATUSES.has(String(j.status || '').toLowerCase())
    );
}

function stopBgJobPolling() {
    if (state.bgPollTimer !== null) {
        clearTimeout(state.bgPollTimer);
        state.bgPollTimer = null;
    }
}

function ensureBgJobPolling() {
    if (state.bgPollTimer !== null) return;
    if (!hasInFlightBgJobs() || !isHostVisible()) return;
    state.bgPollTimer = setTimeout(pollActiveBgJobs, BG_JOB_POLL_INTERVAL_MS);
}

function bindLifecycleCleanup() {
    if (lifecycleCleanupBound || typeof window === 'undefined') return;
    lifecycleCleanupBound = true;
    window.addEventListener('pagehide', stopBgJobPolling);
    window.addEventListener('beforeunload', stopBgJobPolling);
    if (typeof document !== 'undefined') {
        document.addEventListener('visibilitychange', () => {
            if (document.visibilityState === 'hidden') {
                stopBgJobPolling();
            } else if (isHostVisible() && hasInFlightBgJobs()) {
                ensureBgJobPolling();
            }
        });
    }
}

function upsertActiveBgJob(rawJob, { undismiss = false } = {}) {
    if (!rawJob || typeof rawJob !== 'object') return null;
    const jid = getBgJobId(rawJob);
    if (!jid) return null;
    if (undismiss) {
        state.dismissedBgJobIds.delete(jid);
    }
    const existing = state.activeBgJobs.find((j) => getBgJobId(j) === jid);
    const normalized = {
        ...(existing || {}),
        ...rawJob,
        job_id: jid,
        bg_job_id: jid,
        input_type: String(rawJob.input_type || existing?.input_type || 'file').toLowerCase(),
        filename: String(rawJob.filename || existing?.filename || ''),
        status: String(rawJob.status || existing?.status || 'running').toLowerCase(),
        progress: Number.isFinite(Number(rawJob.progress))
            ? Number(rawJob.progress)
            : Number(existing?.progress ?? 0),
        phase: String(rawJob.phase || existing?.phase || 'running'),
        message: String(rawJob.message || existing?.message || ''),
        result_job_id: rawJob.result_job_id || existing?.result_job_id || null,
        result: rawJob.result !== undefined ? rawJob.result : (existing?.result || null),
        error: rawJob.error !== undefined ? rawJob.error : (existing?.error || null),
        updated_at: rawJob.updated_at || Date.now()
    };
    if (existing) {
        Object.assign(existing, normalized);
        return existing;
    }
    state.activeBgJobs.unshift(normalized);
    return normalized;
}

function normalizeDeltaToDmsResult(deltaData) {
    if (!deltaData || typeof deltaData !== 'object') return null;
    return {
        ...deltaData,
        _isDelta: true,
        source_doc_key: deltaData.source_doc_key || '',
        source_doc_version: deltaData.to_source_version || '',
        saved_doc_key: deltaData.translated_doc_key || '',
        saved_doc_version: deltaData.saved_doc_version || '',
        translation_source_ref: deltaData.translation_source_ref || '',
        translated_markdown: typeof deltaData.translated_markdown === 'string' ? deltaData.translated_markdown : '',
        target_lang: deltaData.target_lang || state.dms.targetLang || 'vi',
        detected_source_lang: deltaData.detected_source_lang || 'auto',
        chunk_count: Number(deltaData.retranslated_units ?? deltaData.chunk_count ?? 0),
        glossary_terms_matched: deltaData.glossary_terms_matched !== undefined ? Number(deltaData.glossary_terms_matched) : undefined,
        glossary_terms_applied: Number(deltaData.glossary_terms_applied ?? 0),
        glossary_terms_repaired: Number(deltaData.glossary_terms_repaired ?? 0),
        glossary_terms_missed: Array.isArray(deltaData.glossary_terms_missed) ? deltaData.glossary_terms_missed : [],
        glossary_applied_details: Array.isArray(deltaData.glossary_applied_details) ? deltaData.glossary_applied_details : [],
        provider_used: deltaData.provider_used || 'local',
        model_used: deltaData.model_used || '',
        warnings: Array.isArray(deltaData.warnings) ? deltaData.warnings : [],
        status: deltaData.status || 'completed',
        job_id: deltaData.job_id || null
    };
}

function hydrateCompletedBgJobResult(job, resultPayload, { announce = true } = {}) {
    if (!resultPayload || typeof resultPayload !== 'object') return;
    const inputType = String(job?.input_type || '').toLowerCase();
    const isBatch = inputType === 'batch'
        || resultPayload.input_type === 'batch'
        || Array.isArray(resultPayload.file_results);

    if (inputType === 'file' || isBatch) {
        state.file.error = '';
        state.file.result = isBatch ? { ...resultPayload, _isBatch: true } : { ...resultPayload };
        if (announce) {
            if (isBatch) {
                const okCount = Number(resultPayload.succeeded_files ?? 0);
                const totalCount = Number(resultPayload.total_files ?? 0);
                showToast(
                    t(
                        `Dịch hàng loạt nền hoàn tất: ${okCount}/${totalCount} tệp thành công.`,
                        `Background batch translation completed: ${okCount}/${totalCount} files succeeded.`
                    ),
                    Number(resultPayload.failed_files || 0) > 0 ? 'warning' : 'success',
                    4000
                );
            } else {
                showToast(
                    t(
                        `Dịch tệp nền hoàn tất: ${resultPayload.output_filename || job?.filename || ''}`,
                        `Background file translation completed: ${resultPayload.output_filename || job?.filename || ''}`
                    ),
                    'success',
                    3500
                );
            }
        }
        return;
    }

    if (inputType === 'dms_delta') {
        state.dms.error = '';
        state.dms.errorStatus = 0;
        state.dms.deltaResult = { ...resultPayload };
        state.dms.result = normalizeDeltaToDmsResult(resultPayload);
        if (announce) {
            const reused = Number(resultPayload.reused_units ?? 0);
            const retr = Number(resultPayload.retranslated_units ?? 0);
            const pct = Number(resultPayload.llm_savings_pct ?? 0);
            const ver = resultPayload.saved_doc_version || '';
            showToast(
                t(
                    `Dịch bù Delta hoàn tất (${ver || 'v mới'}): tái sử dụng ${reused}, dịch mới ${retr}, tiết kiệm ${pct}% LLM.`,
                    `Delta re-translation completed (${ver || 'new ver'}): reused ${reused}, re-translated ${retr}, saved ${pct}% LLM.`
                ),
                'success',
                4500
            );
        }
        return;
    }

    // Default: dms_doc
    state.dms.error = '';
    state.dms.errorStatus = 0;
    state.dms.result = { ...resultPayload };
    if (announce) {
        if (resultPayload.saved_doc_key) {
            showToast(
                t(
                    `Dịch DMS nền hoàn tất & đã lưu: ${resultPayload.saved_doc_key} (${resultPayload.saved_doc_version || 'v1'})`,
                    `Background DMS translation saved: ${resultPayload.saved_doc_key} (${resultPayload.saved_doc_version || 'v1'})`
                ),
                'success',
                4200
            );
        } else {
            showToast(
                t('Dịch tài liệu DMS nền hoàn tất.', 'Background DMS document translation completed.'),
                'success',
                3500
            );
        }
    }
}

async function loadActiveBgJobs() {
    if (!state.projectId) return [];
    const targetProject = state.projectId;
    try {
        const res = await apiJson(`/translate/active-jobs?project_id=${encodeURIComponent(targetProject)}`);
        if (state.projectId !== targetProject) return [];
        const incoming = Array.isArray(res?.jobs) ? res.jobs : [];
        const prevById = new Map((state.activeBgJobs || []).map((j) => [getBgJobId(j), j]));
        state.activeBgJobs = incoming.map((item) => {
            const jid = getBgJobId(item);
            const prev = prevById.get(jid);
            return {
                ...item,
                job_id: jid,
                bg_job_id: jid,
                result: item.result !== undefined ? item.result : (prev?.result || null)
            };
        });
        patchBgJobsBarsDom();
        if (hasInFlightBgJobs()) {
            ensureBgJobPolling();
        } else {
            stopBgJobPolling();
        }
        return state.activeBgJobs;
    } catch (_) {
        return [];
    }
}

async function pollActiveBgJobs() {
    state.bgPollTimer = null;
    if (bgPollInFlight) return;
    if (!isHostVisible()) {
        stopBgJobPolling();
        return;
    }

    const inFlight = (state.activeBgJobs || []).filter(
        (j) => j && !TERMINAL_BG_JOB_STATUSES.has(String(j.status || '').toLowerCase())
    );
    if (!inFlight.length) return;

    bgPollInFlight = true;
    const targetProject = state.projectId;
    let shouldRenderFull = false;
    let shouldRefreshHistory = false;
    let shouldRefreshDms = false;

    try {
        const results = await Promise.allSettled(
            inFlight.map((job) => apiJson(
                `/translate/active-jobs/${encodeURIComponent(getBgJobId(job))}?project_id=${encodeURIComponent(targetProject)}`
            ))
        );
        if (state.projectId !== targetProject) return;

        results.forEach((outcome, idx) => {
            const existing = inFlight[idx];
            if (!existing) return;
            const prevStatus = String(existing.status || '').toLowerCase();

            if (outcome.status === 'fulfilled' && outcome.value) {
                const payload = outcome.value;
                const nextStatus = String(payload.status || existing.status || 'running').toLowerCase();
                existing.status = nextStatus;
                existing.progress = Number.isFinite(Number(payload.progress)) ? Number(payload.progress) : existing.progress;
                existing.phase = String(payload.phase || existing.phase || 'running');
                existing.message = String(payload.message || existing.message || '');
                existing.filename = String(payload.filename || existing.filename || '');
                existing.result_job_id = payload.result_job_id || existing.result_job_id || null;
                existing.error = payload.error || null;
                existing.updated_at = payload.updated_at || Date.now();
                if (payload.result !== undefined) {
                    existing.result = payload.result;
                }

                if (!TERMINAL_BG_JOB_STATUSES.has(prevStatus) && nextStatus === 'completed') {
                    shouldRefreshHistory = true;
                    const inputType = String(existing.input_type || '').toLowerCase();
                    if (DMS_BG_INPUT_TYPES.has(inputType)) {
                        shouldRefreshDms = true;
                    }
                    if (payload.result && typeof payload.result === 'object') {
                        hydrateCompletedBgJobResult(existing, payload.result, { announce: true });
                    } else {
                        showToast(
                            t(
                                `Tác vụ dịch nền đã hoàn tất: ${existing.filename || getBgJobId(existing)}`,
                                `Background translation completed: ${existing.filename || getBgJobId(existing)}`
                            ),
                            'success',
                            3500
                        );
                    }
                    if (!isUserTypingInHost()) {
                        shouldRenderFull = true;
                    }
                } else if (!TERMINAL_BG_JOB_STATUSES.has(prevStatus) && nextStatus === 'cancelled') {
                    showToast(
                        t('Đã dừng tác vụ dịch nền theo yêu cầu.', 'Background translation cancelled.'),
                        'info',
                        3000
                    );
                    if (!isUserTypingInHost() && state.activeSubTab === 'dms') {
                        shouldRenderFull = true;
                    }
                } else if (!TERMINAL_BG_JOB_STATUSES.has(prevStatus) && nextStatus === 'failed') {
                    showToast(
                        existing.error || existing.message || t('Tác vụ dịch nền thất bại.', 'Background translation failed.'),
                        'error',
                        4500
                    );
                    if (!isUserTypingInHost() && state.activeSubTab === 'dms') {
                        shouldRenderFull = true;
                    }
                }
            } else if (outcome.status === 'rejected') {
                const errStatus = Number(outcome.reason?.status || 0);
                if (errStatus === 404) {
                    existing.status = 'failed';
                    existing.phase = 'failed';
                    existing.error = t('Tác vụ không còn tồn tại trên máy chủ.', 'Job no longer exists on server.');
                }
            }
        });
    } finally {
        bgPollInFlight = false;
    }

    if (shouldRenderFull) {
        render();
    } else {
        patchBgJobsBarsDom();
    }

    if (shouldRefreshDms) {
        loadDmsDocuments().catch(() => {});
    }
    if (shouldRefreshHistory) {
        refreshHistory().catch(() => {});
    }
    if (hasInFlightBgJobs() && isHostVisible()) {
        ensureBgJobPolling();
    }
}

async function cancelActiveBgJob(bgJobId) {
    const jid = String(bgJobId || '').trim();
    if (!jid) return;
    const job = state.activeBgJobs.find((j) => getBgJobId(j) === jid);
    const prevStatus = job ? job.status : 'running';
    const prevPhase = job ? job.phase : 'running';
    if (job) {
        job.status = 'cancelling';
        job.phase = 'cancelling';
        job.message = t('Đang gửi yêu cầu dừng...', 'Cancellation requested...');
        patchBgJobsBarsDom();
    }
    try {
        const res = await apiJson(
            `/translate/active-jobs/${encodeURIComponent(jid)}/cancel?project_id=${encodeURIComponent(state.projectId)}`,
            { method: 'POST' }
        );
        const nextStatus = String(res?.status || 'cancelling').toLowerCase();
        if (job) {
            job.status = nextStatus;
            if (nextStatus === 'cancelled') {
                job.phase = 'cancelled';
                job.message = t('Đã dừng theo yêu cầu.', 'Cancelled by user');
            }
        }
        showToast(
            nextStatus === 'cancelled'
                ? t('Đã dừng tác vụ dịch nền.', 'Background translation cancelled.')
                : t('Đã gửi lệnh dừng — đang dừng tác vụ...', 'Stop requested — cancelling translation...'),
            'info',
            3000
        );
        patchBgJobsBarsDom();
        if (hasInFlightBgJobs()) ensureBgJobPolling();
    } catch (err) {
        if (job && job.status === 'cancelling') {
            job.status = prevStatus;
            job.phase = prevPhase;
        }
        patchBgJobsBarsDom();
        showToast(err?.message || t('Không thể dừng tác vụ dịch nền.', 'Failed to cancel background job.'), 'error');
    }
}

async function openCompletedBgJobResult(bgJobId) {
    const jid = String(bgJobId || '').trim();
    if (!jid) return;
    let job = state.activeBgJobs.find((j) => getBgJobId(j) === jid);
    if (!job || !job.result) {
        try {
            const detail = await apiJson(
                `/translate/active-jobs/${encodeURIComponent(jid)}?project_id=${encodeURIComponent(state.projectId)}`
            );
            job = upsertActiveBgJob(detail) || detail;
        } catch (err) {
            showToast(err?.message || t('Không tải được kết quả tác vụ.', 'Failed to load job result.'), 'error');
            return;
        }
    }
    if (job?.result && typeof job.result === 'object') {
        hydrateCompletedBgJobResult(job, job.result, { announce: false });
        const inputType = String(job.input_type || '').toLowerCase();
        if (FILE_BG_INPUT_TYPES.has(inputType)) {
            state.activeSubTab = 'file';
        } else if (DMS_BG_INPUT_TYPES.has(inputType)) {
            state.activeSubTab = 'dms';
        }
        render();
    }
}

function getVisibleBgJobs(scope) {
    const allowedTypes = scope === 'dms' ? DMS_BG_INPUT_TYPES : FILE_BG_INPUT_TYPES;
    const visible = (state.activeBgJobs || []).filter(
        (j) => j
            && allowedTypes.has(String(j.input_type || '').toLowerCase())
            && !state.dismissedBgJobIds.has(getBgJobId(j))
    );
    const running = visible.filter((j) => !TERMINAL_BG_JOB_STATUSES.has(String(j.status || '').toLowerCase()));
    const done = visible.filter((j) => TERMINAL_BG_JOB_STATUSES.has(String(j.status || '').toLowerCase()));
    return [...running, ...done].slice(0, MAX_DISPLAY_BG_JOBS);
}

function bgJobTypeLabel(inputType) {
    const tKey = String(inputType || '').toLowerCase();
    if (tKey === 'batch') return 'Batch ZIP';
    if (tKey === 'dms_delta') return t('Delta DMS', 'DMS Delta');
    if (tKey === 'dms_doc') return 'DMS Doc';
    return 'File';
}

function bgJobPhaseLabel(phase) {
    const p = String(phase || '').toLowerCase();
    if (p === 'preparing' || p === 'loading') return t(`${p} · Đang chuẩn bị`, p);
    if (p === 'diffing') return t('diffing · So sánh thay đổi', 'diffing');
    if (p === 'translating') return t('translating · Đang dịch', 'translating');
    if (p === 'translating_delta') return t('translating_delta · Dịch phần thay đổi', 'translating_delta');
    if (p === 'saving' || p === 'ingesting') return t(`${p} · Đang lưu`, p);
    if (p === 'cancelling') return t('cancelling · Đang dừng', 'cancelling');
    if (p === 'cancelled') return t('cancelled · Đã dừng', 'cancelled');
    if (p === 'done' || p === 'completed') return t('done · Hoàn tất', 'done');
    if (p === 'failed') return t('failed · Lỗi', 'failed');
    return p || 'running';
}

function renderBgJobsBarInnerHtml(scope) {
    const jobs = getVisibleBgJobs(scope);
    if (!jobs.length) return '';
    const canCancel = !isJobSaveRestricted();
    const heading = scope === 'dms'
        ? t('Tác vụ dịch DMS / Delta chạy nền', 'Background DMS / Delta Translation Jobs')
        : t('Tác vụ dịch Tệp / Batch chạy nền', 'Background File / Batch Translation Jobs');

    return `
        <div class="trs-pane-head" role="status" aria-live="polite">
            <span class="trs-pane-title">
                <i class="fa-solid fa-bars-progress" aria-hidden="true"></i>
                ${esc(heading)}
                <span class="trs-badge">${esc(String(jobs.length))}</span>
            </span>
        </div>
        ${jobs.map((job) => {
            const jid = getBgJobId(job);
            const status = String(job.status || 'running').toLowerCase();
            const isTerminal = TERMINAL_BG_JOB_STATUSES.has(status);
            const pct = Math.max(0, Math.min(100, Math.round(Number(job.progress ?? (status === 'completed' ? 100 : 0)))));
            const title = job.filename || jid;
            const resultJobId = job.result_job_id || job.result?.job_id || '';
            const outputFilename = job.result?.output_filename || job.filename || `translated_${resultJobId}`;
            const statusBadgeCls = status === 'completed'
                ? 'trs-badge-ok'
                : (status === 'failed'
                    ? 'trs-badge-danger'
                    : (status === 'cancelling'
                        ? 'trs-badge-warn'
                        : (status === 'cancelled' ? '' : 'trs-badge-brand')));

            return `
                <div class="trs-job-card is-${esc(status)}" data-trs-bg-job-id="${esc(jid)}">
                    <div class="trs-job-head">
                        <div class="trs-meta-strip">
                            <span class="trs-badge trs-badge-info">${esc(bgJobTypeLabel(job.input_type))}</span>
                            <strong style="font-size:0.82rem;">${esc(title)}</strong>
                            <span class="trs-badge ${statusBadgeCls}">${esc(status)}</span>
                            <span class="trs-badge">${esc(bgJobPhaseLabel(job.phase))}</span>
                            <span style="font-size:0.78rem;font-weight:700;">${esc(String(pct))}%</span>
                        </div>
                        <div class="trs-actions-row">
                            ${!isTerminal && canCancel ? `
                                <button type="button" class="btn btn-danger btn-sm" data-trs-bg-cancel="${esc(jid)}" ${status === 'cancelling' ? 'disabled' : ''}>
                                    <i class="fa-solid fa-stop" aria-hidden="true"></i>
                                    ${esc(status === 'cancelling' ? t('Đang dừng...', 'Stopping...') : t('Dừng', 'Cancel'))}
                                </button>
                            ` : ''}
                            ${status === 'completed' && resultJobId && FILE_BG_INPUT_TYPES.has(String(job.input_type || '').toLowerCase()) ? `
                                <button type="button" class="btn btn-primary btn-sm" data-trs-bg-download="${esc(resultJobId)}" data-trs-bg-filename="${esc(outputFilename)}">
                                    <i class="fa-solid fa-download" aria-hidden="true"></i>
                                    ${esc(t('Tải xuống', 'Download'))}
                                </button>
                            ` : ''}
                            ${status === 'completed' ? `
                                <button type="button" class="btn btn-secondary btn-sm" data-trs-bg-open="${esc(jid)}">
                                    <i class="fa-solid fa-eye" aria-hidden="true"></i>
                                    ${esc(t('Xem kết quả', 'View Result'))}
                                </button>
                            ` : ''}
                            ${isTerminal ? `
                                <button type="button" class="btn btn-secondary btn-sm" data-trs-bg-dismiss="${esc(jid)}" aria-label="${esc(t('Ẩn tác vụ', 'Dismiss job'))}">
                                    <i class="fa-solid fa-xmark" aria-hidden="true"></i>
                                </button>
                            ` : ''}
                        </div>
                    </div>
                    <div class="trs-progress-track" role="progressbar" aria-valuenow="${esc(String(pct))}" aria-valuemin="0" aria-valuemax="100" aria-label="${esc(title)}">
                        <div class="trs-progress-fill is-${esc(status)}" style="width:${esc(String(pct))}%;"></div>
                    </div>
                    ${job.message && status !== 'failed' ? `<div class="trs-job-msg">${esc(job.message)}</div>` : ''}
                    ${status === 'failed' && job.error ? `<div class="trs-job-err">${esc(job.error)}</div>` : ''}
                </div>
            `;
        }).join('')}
    `;
}

function renderBgJobsBarContainer(barId, scope) {
    const inner = renderBgJobsBarInnerHtml(scope);
    return `<div class="trs-jobs-bar" id="${esc(barId)}"${inner ? '' : ' hidden'}>${inner}</div>`;
}

function bindBgJobsBarEvents(barEl) {
    if (!barEl) return;
    barEl.querySelectorAll('[data-trs-bg-cancel]').forEach((btn) => {
        btn.addEventListener('click', () => {
            const jid = btn.getAttribute('data-trs-bg-cancel');
            if (jid) cancelActiveBgJob(jid);
        });
    });
    barEl.querySelectorAll('[data-trs-bg-open]').forEach((btn) => {
        btn.addEventListener('click', () => {
            const jid = btn.getAttribute('data-trs-bg-open');
            if (jid) openCompletedBgJobResult(jid);
        });
    });
    barEl.querySelectorAll('[data-trs-bg-download]').forEach((btn) => {
        btn.addEventListener('click', async () => {
            const resultJobId = btn.getAttribute('data-trs-bg-download');
            const fname = btn.getAttribute('data-trs-bg-filename') || undefined;
            if (!resultJobId) return;
            btn.disabled = true;
            try {
                await downloadJobArtifact(resultJobId, fname);
            } finally {
                btn.disabled = false;
            }
        });
    });
    barEl.querySelectorAll('[data-trs-bg-dismiss]').forEach((btn) => {
        btn.addEventListener('click', () => {
            const jid = btn.getAttribute('data-trs-bg-dismiss');
            if (jid) state.dismissedBgJobIds.add(jid);
            patchBgJobsBarsDom();
        });
    });
}

function patchBgJobsBarsDom() {
    const host = getHost();
    if (!host) return;
    const targets = [
        { id: '#trsFileJobsBar', scope: 'file' },
        { id: '#trsDmsJobsBar', scope: 'dms' }
    ];
    targets.forEach(({ id, scope }) => {
        const barEl = host.querySelector(id);
        if (!barEl) return;
        const inner = renderBgJobsBarInnerHtml(scope);
        if (!inner) {
            barEl.hidden = true;
            barEl.innerHTML = '';
            return;
        }
        barEl.hidden = false;
        barEl.innerHTML = inner;
        bindBgJobsBarEvents(barEl);
    });
}

// =========================================================================
// Sub-Tab 1 Actions: Text Translation (SSE Streaming + Sync Fallback)
// =========================================================================

function cancelTextStream() {
    const tx = state.text;
    if (tx.abortController) {
        tx.stoppedByUser = true;
        try {
            tx.abortController.abort();
        } catch (_) {
            // Ignore abort error
        }
        tx.abortController = null;
    }
    tx.streaming = false;
    render();
}

function updateStreamingOutputDom() {
    const host = getHost();
    if (!host) return;
    const tx = state.text;
    const outBox = host.querySelector('#trsTextOutputBox');
    if (outBox) {
        if (!tx.translatedText) {
            outBox.innerHTML = `<span class="trs-output-empty">${esc(t('Đang nhận bản dịch...', 'Receiving translation...'))}</span>`;
        } else if (tx.viewMode === 'rendered' && tx.preserveMarkdown && PBWorkbench?.renderSafeMarkdown) {
            outBox.innerHTML = PBWorkbench.renderSafeMarkdown(tx.translatedText);
        } else {
            outBox.innerHTML = `<pre class="trs-output-raw">${esc(tx.translatedText)}</pre>`;
        }
    }
    const progressEl = host.querySelector('#trsStreamProgressBadge');
    if (progressEl && tx.streaming) {
        const chunkText = tx.totalChunks > 0
            ? `${Math.min(tx.chunkIndex + 1, tx.totalChunks)} / ${tx.totalChunks}`
            : '...';
        progressEl.textContent = `${t('Đang dịch đoạn', 'Streaming chunk')} ${chunkText}`;
    }
}

export async function translateText(inputOpts = null) {
    const tx = state.text;
    if (typeof inputOpts === 'string') {
        tx.sourceText = inputOpts;
    } else if (inputOpts && typeof inputOpts === 'object') {
        if (typeof inputOpts.text === 'string') tx.sourceText = inputOpts.text;
        if (inputOpts.source_lang) tx.sourceLang = String(inputOpts.source_lang);
        if (inputOpts.target_lang) tx.targetLang = String(inputOpts.target_lang);
        if (inputOpts.tone_preset) tx.tonePreset = String(inputOpts.tone_preset);
        if (typeof inputOpts.use_glossary === 'boolean') tx.useGlossary = inputOpts.use_glossary;
        if (typeof inputOpts.preserve_markdown === 'boolean') tx.preserveMarkdown = inputOpts.preserve_markdown;
        if (typeof inputOpts.save_job === 'boolean') tx.saveJob = inputOpts.save_job;
    }

    if (tx.streaming) return null;

    const rawText = String(tx.sourceText || '');
    if (!rawText.trim()) {
        tx.error = t('Vui lòng nhập nội dung cần dịch.', 'Please enter text to translate.');
        render();
        return null;
    }
    if (rawText.length > MAX_TEXT_CHARS) {
        tx.error = t(
            `Văn bản vượt quá giới hạn tối đa ${MAX_TEXT_CHARS.toLocaleString()} ký tự.`,
            `Text exceeds maximum limit of ${MAX_TEXT_CHARS.toLocaleString()} characters.`
        );
        render();
        return null;
    }

    const controller = new AbortController();
    tx.abortController = controller;
    tx.streaming = true;
    tx.stoppedByUser = false;
    tx.error = '';
    tx.translatedText = '';
    tx.meta = null;
    tx.result = null;
    tx.chunkIndex = 0;
    tx.totalChunks = 0;
    render();

    const payload = {
        project_id: state.projectId,
        branch: state.branch || 'main',
        source_id: state.sourceId || '__default__',
        text: rawText,
        source_lang: tx.sourceLang || 'auto',
        target_lang: tx.targetLang || 'vi',
        tone_preset: tx.tonePreset || 'technical_spec',
        use_glossary: Boolean(tx.useGlossary),
        preserve_markdown: Boolean(tx.preserveMarkdown),
        domain_role: tx.tonePreset === 'natural_general' ? 'general' : tx.tonePreset,
        save_job: Boolean(tx.saveJob) && !isJobSaveRestricted()
    };

    let accumulated = '';
    let donePayload = null;

    try {
        const sseRes = await consumeSsePost('/translate/stream', payload, {
            signal: controller.signal,
            onMeta: (meta) => {
                tx.meta = meta || {};
                tx.totalChunks = Number(meta?.total_chunks || 0);
                updateStreamingOutputDom();
            },
            onDelta: (delta) => {
                const piece = typeof delta?.text === 'string'
                    ? delta.text
                    : (typeof delta === 'string' ? delta : '');
                if (piece) accumulated += piece;
                tx.translatedText = accumulated;
                if (typeof delta?.chunk_index === 'number') tx.chunkIndex = delta.chunk_index;
                if (typeof delta?.total_chunks === 'number') tx.totalChunks = delta.total_chunks;
                updateStreamingOutputDom();
            },
            onDone: (done) => {
                donePayload = done || {};
                if (typeof donePayload.translated_text === 'string' && donePayload.translated_text.length > 0) {
                    accumulated = donePayload.translated_text;
                }
                tx.translatedText = accumulated;
                tx.result = {
                    ...(tx.meta || {}),
                    ...donePayload,
                    translated_text: accumulated
                };
            },
            onError: (errEvt) => {
                tx.error = String(errEvt?.message || errEvt?.error || t('Lỗi dịch thuật', 'Translation failed'));
            }
        });

        if (sseRes.fallback) {
            const syncRes = await apiJson('/translate', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload),
                signal: controller.signal
            });
            tx.result = syncRes || {};
            tx.translatedText = String(syncRes?.translated_text || '');
            donePayload = tx.result;
        } else if (!donePayload) {
            tx.result = {
                ...(tx.meta || {}),
                translated_text: accumulated,
                chunk_count: tx.totalChunks || 1
            };
            donePayload = tx.result;
        }

        if (payload.save_job) {
            refreshHistory().catch(() => {});
        }
    } catch (err) {
        if (err?.name === 'AbortError' || tx.stoppedByUser) {
            tx.stoppedByUser = true;
            if (!tx.result && accumulated) {
                tx.result = { ...(tx.meta || {}), translated_text: accumulated, status: 'cancelled' };
            }
        } else {
            tx.error = err?.message || t('Không thể dịch văn bản.', 'Text translation failed.');
        }
    } finally {
        tx.streaming = false;
        tx.abortController = null;
        render();
    }

    return donePayload;
}

async function copyTextToClipboard(content) {
    const str = String(content || '');
    if (!str) {
        showToast(t('Chưa có nội dung để sao chép.', 'Nothing to copy yet.'), 'warning');
        return;
    }
    try {
        if (navigator?.clipboard?.writeText) {
            await navigator.clipboard.writeText(str);
            showToast(t('Đã sao chép bản dịch vào clipboard.', 'Copied translation to clipboard.'), 'success', 2500);
            return;
        }
    } catch (_) {
        // Fallback below
    }
    try {
        const tmp = document.createElement('textarea');
        tmp.value = str;
        tmp.style.position = 'fixed';
        tmp.style.opacity = '0';
        document.body.appendChild(tmp);
        tmp.select();
        document.execCommand('copy');
        tmp.remove();
        showToast(t('Đã sao chép bản dịch vào clipboard.', 'Copied translation to clipboard.'), 'success', 2500);
    } catch (_) {
        showToast(t('Không thể truy cập clipboard.', 'Clipboard access unavailable.'), 'error');
    }
}

// =========================================================================
// Sub-Tab 2 Actions: File Translation (Single File & Batch Multi-File / ZIP)
// =========================================================================

function getFileExtLower(filename) {
    const name = String(filename || '').toLowerCase();
    const dotIdx = name.lastIndexOf('.');
    return dotIdx >= 0 ? name.slice(dotIdx) : '';
}

function isBatchFileSelection(files) {
    const list = Array.isArray(files) ? files : [];
    if (list.length > 1) return true;
    if (list.length === 1) {
        return getFileExtLower(list[0]?.name) === '.zip';
    }
    return false;
}

function setSelectedUploadFiles(fileList, { append = false } = {}) {
    const fState = state.file;
    const incoming = Array.from(fileList || []).filter(Boolean);
    if (!incoming.length) {
        if (!append) {
            fState.selectedFiles = [];
            fState.selectedFile = null;
        }
        render();
        return;
    }

    const unsupported = [];
    const valid = [];
    for (const file of incoming) {
        const ext = getFileExtLower(file.name);
        if (!ALLOWED_FILE_INPUT_EXTENSIONS.includes(ext)) {
            unsupported.push(`${file.name || '?'} (${ext || '?'})`);
        } else {
            valid.push(file);
        }
    }

    if (unsupported.length) {
        fState.error = t(
            `Định dạng tệp không được hỗ trợ: ${unsupported.join(', ')}. Hỗ trợ: ${ALLOWED_FILE_INPUT_EXTENSIONS.join(', ')}.`,
            `Unsupported file type(s): ${unsupported.join(', ')}. Allowed: ${ALLOWED_FILE_INPUT_EXTENSIONS.join(', ')}.`
        );
        if (!valid.length) {
            render();
            return;
        }
    }

    const incomingZips = valid.filter((f) => getFileExtLower(f.name) === '.zip');
    if (incomingZips.length > 0) {
        if (valid.length > 1) {
            fState.error = t(
                'Vui lòng chọn 1 tệp .zip duy nhất HOẶC nhiều tệp tài liệu lẻ (không trộn .zip với tệp lẻ).',
                'Please upload either a single .zip archive OR individual document files (do not mix .zip with other files).'
            );
            render();
            return;
        }
        fState.selectedFiles = [incomingZips[0]];
        fState.selectedFile = incomingZips[0];
        if (!unsupported.length) fState.error = '';
        render();
        return;
    }

    const existingHasZip = fState.selectedFiles.some((f) => getFileExtLower(f.name) === '.zip');
    const baseList = (append && !existingHasZip) ? [...fState.selectedFiles] : [];
    const seen = new Set(baseList.map((f) => `${f.name}::${f.size}::${f.lastModified || 0}`));
    for (const file of valid) {
        const key = `${file.name}::${file.size}::${file.lastModified || 0}`;
        if (!seen.has(key)) {
            seen.add(key);
            baseList.push(file);
        }
    }

    fState.selectedFiles = baseList;
    fState.selectedFile = baseList[0] || null;
    if (!unsupported.length) fState.error = '';
    render();
}

function setSelectedUploadFile(file) {
    setSelectedUploadFiles(file ? [file] : [], { append: false });
}

function removeSelectedUploadFile(idx) {
    const fState = state.file;
    if (idx < 0 || idx >= fState.selectedFiles.length) return;
    fState.selectedFiles = fState.selectedFiles.filter((_, i) => i !== idx);
    fState.selectedFile = fState.selectedFiles[0] || null;
    fState.error = '';
    render();
}

function clearSelectedUploadFiles() {
    const fState = state.file;
    fState.selectedFiles = [];
    fState.selectedFile = null;
    fState.error = '';
    render();
}

async function runFileTranslation() {
    const fState = state.file;
    if (fState.loading) return;
    const files = fState.selectedFiles.length
        ? fState.selectedFiles
        : (fState.selectedFile ? [fState.selectedFile] : []);
    if (!files.length) {
        fState.error = t('Vui lòng chọn hoặc kéo thả tệp cần dịch.', 'Please select or drop file(s) to translate.');
        render();
        return;
    }

    const batchMode = isBatchFileSelection(files);
    fState.loading = true;
    fState.error = '';
    fState.result = null;
    render();

    try {
        const fd = new FormData();
        fd.append('project_id', state.projectId);
        fd.append('branch', state.branch || 'main');
        fd.append('source_id', state.sourceId || '__default__');
        fd.append('source_lang', fState.sourceLang || 'auto');
        fd.append('target_lang', fState.targetLang || 'vi');
        fd.append('tone_preset', fState.tonePreset || 'technical_spec');
        fd.append('output_mode', fState.outputMode || 'replace');
        fd.append('use_glossary', String(Boolean(fState.useGlossary)));
        fd.append('translate_headers', String(Boolean(fState.translateHeaders)));

        const runInBg = Boolean(fState.background);
        if (runInBg) {
            fd.append('background', 'true');
        }

        if (batchMode) {
            for (const file of files) {
                fd.append('files', file);
            }
            const { status, data } = await apiJsonWithStatus('/translate/batch', {
                method: 'POST',
                body: fd
            });
            if (isBgAcceptedResponse(status, data)) {
                const batchLabel = files.length === 1
                    ? files[0].name
                    : `${files.length} files (${files[0].name}...)`;
                upsertActiveBgJob(
                    {
                        ...(data || {}),
                        input_type: data?.input_type || 'batch',
                        filename: data?.filename || batchLabel
                    },
                    { undismiss: true }
                );
                showToast(
                    t(
                        'Đã khởi chạy dịch hàng loạt chạy nền — bạn có thể tiếp tục làm việc hoặc dừng bất cứ lúc nào.',
                        'Started background batch translation — you can keep working or cancel anytime.'
                    ),
                    'info',
                    3500
                );
                ensureBgJobPolling();
                return;
            }
            fState.result = { ...(data || {}), _isBatch: true };
            const okCount = Number(fState.result.succeeded_files ?? 0);
            const totalCount = Number(fState.result.total_files ?? files.length);
            showToast(
                t(
                    `Dịch hàng loạt hoàn tất: ${okCount}/${totalCount} tệp thành công.`,
                    `Batch translation completed: ${okCount}/${totalCount} files succeeded.`
                ),
                fState.result.failed_files > 0 ? 'warning' : 'success',
                3500
            );
        } else {
            fd.append('save_job', String(Boolean(fState.saveJob) && !isJobSaveRestricted()));
            fd.append('file', files[0]);

            const { status, data } = await apiJsonWithStatus('/translate/file', {
                method: 'POST',
                body: fd
            });
            if (isBgAcceptedResponse(status, data)) {
                upsertActiveBgJob(
                    {
                        ...(data || {}),
                        input_type: data?.input_type || 'file',
                        filename: data?.filename || files[0].name
                    },
                    { undismiss: true }
                );
                showToast(
                    t(
                        `Đã khởi chạy dịch tệp chạy nền: ${files[0].name}`,
                        `Started background file translation: ${files[0].name}`
                    ),
                    'info',
                    3500
                );
                ensureBgJobPolling();
                return;
            }
            fState.result = data || {};
            showToast(t('Dịch tệp hoàn tất.', 'File translation completed.'), 'success', 3000);
        }

        if (fState.result?.job_id) {
            refreshHistory().catch(() => {});
        }
    } catch (err) {
        fState.error = err?.message || t(
            batchMode ? 'Dịch hàng loạt thất bại.' : 'Dịch tệp thất bại.',
            batchMode ? 'Batch translation failed.' : 'File translation failed.'
        );
    } finally {
        fState.loading = false;
        render();
    }
}

async function downloadJobArtifact(jobId, fallbackFilename) {
    if (!jobId) return;
    const url = buildJobDownloadUrl(jobId, state.projectId);
    try {
        const dlName = await authenticatedDownload(url, fallbackFilename || `translated_${jobId}`);
        showToast(`${t('Đã tải xuống', 'Downloaded')}: ${dlName}`, 'success', 2500);
    } catch (err) {
        showToast(err?.message || t('Tải xuống thất bại.', 'Download failed.'), 'error');
    }
}

// =========================================================================
// Sub-Tab 3 Actions: DMS Document Translation
// =========================================================================

function rebuildStaleDocMap(list) {
    const map = new Map();
    (Array.isArray(list) ? list : []).forEach((item) => {
        const dk = String(item?.doc_key || '').trim();
        if (dk) map.set(dk, item);
    });
    state.dms.staleDocMap = map;
}

async function loadStaleDmsDocs({ skipRender = false } = {}) {
    const dms = state.dms;
    const targetProject = state.projectId;
    const targetBranch = state.branch || 'main';
    dms.staleLoading = true;
    try {
        const params = new URLSearchParams({
            project_id: targetProject,
            branch: targetBranch
        });
        if (state.sourceId) params.set('source_id', state.sourceId);

        const data = await apiJson(`/translate/stale-docs?${params.toString()}`);
        if (state.projectId !== targetProject || (state.branch || 'main') !== targetBranch) return [];
        const list = Array.isArray(data?.stale_docs) ? data.stale_docs : [];
        dms.staleDocs = list;
        rebuildStaleDocMap(list);
        return list;
    } catch (_) {
        if (state.projectId === targetProject) {
            dms.staleDocs = [];
            rebuildStaleDocMap([]);
        }
        return [];
    } finally {
        dms.staleLoading = false;
        if (!skipRender && isTabActive()) render();
    }
}

async function loadDmsDocuments() {
    const dms = state.dms;
    const targetProject = state.projectId;
    dms.docsLoading = true;
    dms.docsError = '';
    render();

    try {
        const params = new URLSearchParams({
            project_id: targetProject,
            status: 'all'
        });
        if (state.branch) params.set('branch', state.branch);
        if (state.sourceId) params.set('source_id', state.sourceId);

        const [data] = await Promise.all([
            apiJson(`/sources/documents?${params.toString()}`),
            loadStaleDmsDocs({ skipRender: true })
        ]);
        if (state.projectId !== targetProject) return;
        const list = Array.isArray(data?.documents) ? data.documents : (Array.isArray(data) ? data : []);
        dms.docs = list;

        const hasSelected = dms.docKey && list.some((d) => d.doc_key === dms.docKey);
        if (!hasSelected) {
            dms.docKey = list.length > 0 ? String(list[0].doc_key || '') : '';
            dms.version = 'latest';
            dms.versions = [];
        }
        if (dms.docKey) {
            await loadDmsDocVersions(dms.docKey, { skipRender: true });
        }
    } catch (err) {
        dms.docsError = err?.message || t('Không thể tải danh sách tài liệu DMS.', 'Failed to load DMS documents.');
        dms.docs = [];
    } finally {
        dms.docsLoading = false;
        render();
    }
}

async function loadDmsDocVersions(docKey, { skipRender = false } = {}) {
    const dms = state.dms;
    const dk = String(docKey || '').trim();
    if (!dk) {
        dms.versions = [];
        dms.version = 'latest';
        if (!skipRender) render();
        return;
    }
    dms.versionsLoading = true;
    if (!skipRender) render();

    try {
        const params = new URLSearchParams({
            project_id: state.projectId,
            branch: state.branch || 'main'
        });
        if (state.sourceId) params.set('source_id', state.sourceId);

        const data = await apiJson(`/sources/documents/${encodeURIComponent(dk)}/versions?${params.toString()}`);
        dms.versions = Array.isArray(data?.versions) ? data.versions : [];
        if (dms.version !== 'latest' && !dms.versions.some((v) => v.version === dms.version)) {
            dms.version = 'latest';
        }
    } catch (_) {
        dms.versions = [];
        dms.version = 'latest';
    } finally {
        dms.versionsLoading = false;
        if (!skipRender) render();
    }
}

async function runDmsTranslation() {
    const dms = state.dms;
    if (dms.loading) return;
    const dk = String(dms.docKey || '').trim();
    if (!dk) {
        dms.error = t('Vui lòng chọn tài liệu DMS cần dịch.', 'Please select a DMS document to translate.');
        dms.errorStatus = 400;
        render();
        return;
    }

    dms.loading = true;
    dms.error = '';
    dms.errorStatus = 0;
    dms.result = null;
    render();

    const canSaveDoc = Boolean(dms.saveAsDoc) && !isWriteRestricted();
    const payload = {
        project_id: state.projectId,
        branch: state.branch || 'main',
        source_id: state.sourceId || undefined,
        doc_key: dk,
        version: dms.version || 'latest',
        source_lang: dms.sourceLang || 'auto',
        target_lang: dms.targetLang || 'vi',
        tone_preset: dms.tonePreset || 'technical_spec',
        use_glossary: Boolean(dms.useGlossary),
        domain_role: dms.tonePreset === 'natural_general' ? 'general' : dms.tonePreset,
        save_as_doc: canSaveDoc,
        background: Boolean(dms.background)
    };
    if (canSaveDoc) {
        if (dms.targetDocKey.trim()) payload.target_doc_key = dms.targetDocKey.trim();
        if (dms.targetTitle.trim()) payload.target_title = dms.targetTitle.trim();
        if (dms.targetFolderPath.trim()) payload.target_folder_path = dms.targetFolderPath.trim();
    }

    try {
        const { status, data } = await apiJsonWithStatus('/translate/dms-doc', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        });
        if (isBgAcceptedResponse(status, data)) {
            upsertActiveBgJob(
                {
                    ...(data || {}),
                    input_type: data?.input_type || 'dms_doc',
                    filename: data?.filename || dk
                },
                { undismiss: true }
            );
            showToast(
                t(
                    `Đã khởi chạy dịch tài liệu DMS chạy nền: ${dk}`,
                    `Started background DMS translation: ${dk}`
                ),
                'info',
                3500
            );
            ensureBgJobPolling();
            return;
        }
        dms.deltaResult = null;
        dms.result = data || {};
        if (dms.result.saved_doc_key) {
            showToast(
                t(
                    `Đã dịch và lưu tài liệu mới: ${dms.result.saved_doc_key} (${dms.result.saved_doc_version || 'v1'})`,
                    `Translated and saved new DMS doc: ${dms.result.saved_doc_key} (${dms.result.saved_doc_version || 'v1'})`
                ),
                'success',
                4200
            );
            loadDmsDocuments().catch(() => {});
        } else {
            showToast(t('Dịch tài liệu DMS hoàn tất.', 'DMS document translation completed.'), 'success', 3000);
        }
        if (dms.result.job_id) {
            refreshHistory().catch(() => {});
        }
    } catch (err) {
        dms.errorStatus = Number(err?.status || 0);
        if (dms.errorStatus === 403) {
            dms.error = t(
                `Không có quyền truy cập/lưu tài liệu DMS (ACL 403): ${err.message}`,
                `DMS ACL / Permission denied (HTTP 403): ${err.message}`
            );
        } else {
            dms.error = err?.message || t('Dịch tài liệu DMS thất bại.', 'DMS document translation failed.');
        }
    } finally {
        dms.loading = false;
        render();
    }
}

async function runDmsDeltaRetranslate(translatedDocKey, { switchToDms = false } = {}) {
    const dms = state.dms;
    const dk = String(translatedDocKey || '').trim();
    if (!dk) return;
    if (isWriteRestricted()) {
        showToast(
            t('Cần quyền doc:write để thực hiện dịch bù Delta.', 'Requires doc:write permission to run Delta re-translation.'),
            'warning',
            3500
        );
        return;
    }
    if (dms.deltaRunningDocKey || isDeltaBgRunningForDoc(dk)) return;

    if (switchToDms && state.activeSubTab !== 'dms') {
        state.activeSubTab = 'dms';
    }

    const staleItem = dms.staleDocMap.get(dk);
    dms.deltaRunningDocKey = dk;
    dms.error = '';
    dms.errorStatus = 0;
    render();

    const payload = {
        project_id: state.projectId,
        translated_doc_key: dk,
        branch: staleItem?.branch || state.branch || 'main',
        tone_preset: dms.tonePreset || 'technical_spec',
        use_glossary: Boolean(dms.useGlossary),
        preserve_markdown: true,
        background: Boolean(dms.background)
    };
    const effSourceId = staleItem?.source_id || state.sourceId || '';
    if (effSourceId) {
        payload.source_id = effSourceId;
    }

    try {
        const { status, data } = await apiJsonWithStatus('/translate/dms-doc/delta-retranslate', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        });
        if (isBgAcceptedResponse(status, data)) {
            upsertActiveBgJob(
                {
                    ...(data || {}),
                    input_type: 'dms_delta',
                    filename: data?.filename || dk
                },
                { undismiss: true }
            );
            showToast(
                t(
                    `Đã khởi chạy dịch bù Delta nền cho "${dk}" — bạn có thể dừng bất cứ lúc nào.`,
                    `Started background Delta re-translation for "${dk}" — cancellable anytime.`
                ),
                'info',
                3800
            );
            ensureBgJobPolling();
            return;
        }

        dms.deltaResult = data || {};
        dms.result = normalizeDeltaToDmsResult(dms.deltaResult);
        const reused = Number(dms.deltaResult.reused_units ?? 0);
        const retr = Number(dms.deltaResult.retranslated_units ?? 0);
        const pct = Number(dms.deltaResult.llm_savings_pct ?? 0);
        const newVer = dms.deltaResult.saved_doc_version || '';
        showToast(
            t(
                `Dịch bù Delta hoàn tất (${newVer || 'v mới'}): tái sử dụng ${reused}, dịch mới ${retr}, tiết kiệm ${pct}% LLM.`,
                `Delta re-translation completed (${newVer || 'new ver'}): reused ${reused}, re-translated ${retr}, saved ${pct}% LLM.`
            ),
            'success',
            4500
        );
        loadDmsDocuments().catch(() => {});
        refreshHistory().catch(() => {});
    } catch (err) {
        dms.errorStatus = Number(err?.status || 0);
        if (dms.errorStatus === 403) {
            dms.error = t(
                `Không có quyền dịch bù Delta tài liệu DMS (ACL 403): ${err.message}`,
                `DMS ACL / Permission denied for Delta re-translation (HTTP 403): ${err.message}`
            );
        } else {
            dms.error = err?.message || t('Dịch bù Delta thất bại.', 'Delta re-translation failed.');
        }
        showToast(dms.error, 'error', 4500);
    } finally {
        dms.deltaRunningDocKey = '';
        render();
    }
}

// =========================================================================
// Sub-Tab 4 Actions: Glossary CRUD & Translation History
// =========================================================================

async function loadGlossary() {
    const gl = state.glossary;
    gl.loading = true;
    gl.error = '';
    render();

    try {
        const params = new URLSearchParams({ project_id: state.projectId });
        if (gl.filterSourceLang) params.set('source_lang', gl.filterSourceLang);
        if (gl.filterTargetLang) params.set('target_lang', gl.filterTargetLang);
        if (gl.filterDomainRole) params.set('domain_role', gl.filterDomainRole);
        if (gl.filterQ.trim()) params.set('q', gl.filterQ.trim());

        const data = await apiJson(`/translate/glossary?${params.toString()}`);
        gl.terms = Array.isArray(data?.terms) ? data.terms : [];
    } catch (err) {
        gl.error = err?.message || t('Không thể tải Project Glossary.', 'Failed to load Project Glossary.');
        gl.terms = [];
    } finally {
        gl.loading = false;
        render();
    }
}

function resetGlossaryForm() {
    state.glossary.editingId = null;
    state.glossary.quickMultiMode = false;
    state.glossary.form = {
        source_term: '',
        target_term: '',
        source_lang: 'auto',
        target_lang: 'vi',
        domain_role: 'general',
        do_not_translate: false,
        case_sensitive: false,
        context_note: ''
    };
    state.glossary.multiForm = {
        ja_term: '',
        vi_term: '',
        en_term: '',
        domain_role: 'general',
        context_note: '',
        do_not_translate: false,
        case_sensitive: false,
        bidirectional: true
    };
}

function openGlossaryEdit(termId) {
    const found = state.glossary.terms.find((item) => item.id === termId);
    if (!found) return;
    state.glossary.editingId = found.id;
    state.glossary.quickMultiMode = false;
    state.glossary.showForm = true;
    state.glossary.form = {
        source_term: String(found.source_term || ''),
        target_term: String(found.target_term || ''),
        source_lang: String(found.source_lang || 'auto'),
        target_lang: String(found.target_lang || 'vi'),
        domain_role: String(found.domain_role || 'general'),
        do_not_translate: Boolean(found.do_not_translate),
        case_sensitive: Boolean(found.case_sensitive),
        context_note: String(found.context_note || '')
    };
    render();
}

async function saveMultiGlossaryTerms() {
    const gl = state.glossary;
    if (gl.saving) return;
    const mf = gl.multiForm;
    const jaTerm = String(mf.ja_term || '').trim();
    const viTerm = String(mf.vi_term || '').trim();
    const enTerm = String(mf.en_term || '').trim();
    const isDnt = Boolean(mf.do_not_translate);
    const isBidir = Boolean(mf.bidirectional) && !isDnt;
    const domainRole = mf.domain_role || 'general';
    const contextNote = String(mf.context_note || '').trim();
    const caseSensitive = Boolean(mf.case_sensitive);

    const filledTerms = [jaTerm, viTerm, enTerm].filter(Boolean);
    const primaryLabel = jaTerm || enTerm || viTerm;

    if (isDnt) {
        if (!primaryLabel) {
            gl.error = t(
                'Vui lòng nhập thuật ngữ cần khóa không dịch (DNT) ở ít nhất 1 ô ngôn ngữ.',
                'Enter a term to lock as Do Not Translate (DNT) in at least one language field.'
            );
            render();
            return;
        }
    } else if (filledTerms.length < 2) {
        gl.error = t(
            'Vui lòng nhập ít nhất 2 trong 3 ngôn ngữ (JA, VI, EN), hoặc bật "Không dịch (DNT)".',
            'Enter at least 2 of the 3 languages (JA, VI, EN), or enable "Do Not Translate (DNT)".'
        );
        render();
        return;
    }

    const entries = [];
    const pushPair = (label, srcTerm, tgtTerm, srcLang, tgtLang) => {
        entries.push({
            label,
            body: {
                project_id: state.projectId,
                source_term: srcTerm,
                target_term: tgtTerm,
                source_lang: srcLang,
                target_lang: tgtLang,
                domain_role: domainRole,
                do_not_translate: false,
                case_sensitive: caseSensitive,
                context_note: contextNote
            }
        });
    };

    if (isDnt) {
        entries.push({
            label: 'DNT',
            body: {
                project_id: state.projectId,
                source_term: primaryLabel,
                target_term: '',
                source_lang: 'auto',
                target_lang: 'auto',
                domain_role: domainRole,
                do_not_translate: true,
                case_sensitive: caseSensitive,
                context_note: contextNote
            }
        });
    } else {
        if (jaTerm && viTerm) {
            pushPair('JA→VI', jaTerm, viTerm, 'ja', 'vi');
        }
        if (jaTerm && enTerm) {
            pushPair('JA→EN', jaTerm, enTerm, 'ja', 'en');
        }
        if (enTerm && viTerm) {
            pushPair('EN→VI', enTerm, viTerm, 'en', 'vi');
        }
        if (isBidir) {
            if (jaTerm && viTerm) {
                pushPair('VI→JA', viTerm, jaTerm, 'vi', 'ja');
            }
            if (jaTerm && enTerm) {
                pushPair('EN→JA', enTerm, jaTerm, 'en', 'ja');
            }
            if (enTerm && viTerm) {
                pushPair('VI→EN', viTerm, enTerm, 'vi', 'en');
            }
        }
    }

    gl.saving = true;
    gl.error = '';
    render();

    const savedLabels = [];
    const failedMessages = [];

    try {
        for (const item of entries) {
            try {
                await apiJson('/translate/glossary', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(item.body)
                });
                savedLabels.push(item.label);
            } catch (err) {
                failedMessages.push(`${item.label}: ${err?.message || t('Lỗi lưu', 'Save failed')}`);
            }
        }

        if (failedMessages.length === 0) {
            const summaryMsg = isDnt
                ? t(`Đã lưu khóa không dịch (DNT) cho "${primaryLabel}".`, `Saved Do Not Translate lock for "${primaryLabel}".`)
                : t(
                    `Đã lưu ${savedLabels.length} cặp thuật ngữ (${savedLabels.join(', ')}) cho "${primaryLabel}".`,
                    `Saved ${savedLabels.length} glossary pairs (${savedLabels.join(', ')}) for "${primaryLabel}".`
                );
            showToast(summaryMsg, 'success', 3500);
            resetGlossaryForm();
            gl.showForm = false;
            await loadGlossary();
        } else {
            gl.error = failedMessages.join(' | ');
            if (savedLabels.length > 0) {
                showToast(
                    t(
                        `Đã lưu ${savedLabels.length}/${entries.length} cặp (${savedLabels.join(', ')}), một số cặp gặp lỗi.`,
                        `Saved ${savedLabels.length}/${entries.length} pairs (${savedLabels.join(', ')}); some failed.`
                    ),
                    'warning',
                    4000
                );
                await loadGlossary();
            } else {
                gl.saving = false;
                render();
            }
        }
    } finally {
        gl.saving = false;
    }
}

async function saveGlossaryTerm() {
    const gl = state.glossary;
    if (gl.saving) return;
    if (!gl.editingId && gl.quickMultiMode) {
        return saveMultiGlossaryTerms();
    }
    const f = gl.form;
    const srcTerm = String(f.source_term || '').trim();
    const tgtTerm = String(f.target_term || '').trim();
    if (!srcTerm) {
        gl.error = t('Thuật ngữ nguồn (source_term) là bắt buộc.', 'Source term is required.');
        render();
        return;
    }
    if (!f.do_not_translate && !tgtTerm) {
        gl.error = t(
            'Vui lòng nhập thuật ngữ đích hoặc bật cờ "Không dịch (Do Not Translate)".',
            'Enter a target term or enable "Do Not Translate".'
        );
        render();
        return;
    }

    gl.saving = true;
    gl.error = '';
    render();

    const body = {
        project_id: state.projectId,
        source_term: srcTerm,
        target_term: f.do_not_translate ? '' : tgtTerm,
        source_lang: f.source_lang || 'auto',
        target_lang: f.target_lang || 'vi',
        domain_role: f.domain_role || 'general',
        do_not_translate: Boolean(f.do_not_translate),
        case_sensitive: Boolean(f.case_sensitive),
        context_note: String(f.context_note || '').trim()
    };

    try {
        if (gl.editingId) {
            await apiJson(`/translate/glossary/${encodeURIComponent(gl.editingId)}`, {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(body)
            });
            showToast(t('Đã cập nhật thuật ngữ glossary.', 'Updated glossary term.'), 'success', 2500);
        } else {
            await apiJson('/translate/glossary', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(body)
            });
            showToast(t('Đã thêm thuật ngữ vào glossary.', 'Added glossary term.'), 'success', 2500);
        }
        resetGlossaryForm();
        gl.showForm = false;
        await loadGlossary();
    } catch (err) {
        gl.error = err?.message || t('Lưu thuật ngữ thất bại.', 'Failed to save glossary term.');
        gl.saving = false;
        render();
    } finally {
        gl.saving = false;
    }
}

async function deleteGlossaryTerm(termId) {
    const term = state.glossary.terms.find((item) => item.id === termId);
    const label = term ? term.source_term : termId;
    let confirmed = true;
    if (PBWorkbench && typeof PBWorkbench.confirmAction === 'function') {
        confirmed = await PBWorkbench.confirmAction({
            title: t('Xóa thuật ngữ Glossary', 'Delete Glossary Term'),
            message: t(
                `Bạn có chắc muốn xóa thuật ngữ "${label}" khỏi dự án?`,
                `Are you sure you want to delete glossary term "${label}"?`
            ),
            confirmText: t('Xóa', 'Delete'),
            danger: true
        });
    }
    if (!confirmed) return;

    try {
        await apiJson(
            `/translate/glossary/${encodeURIComponent(termId)}?project_id=${encodeURIComponent(state.projectId)}`,
            { method: 'DELETE' }
        );
        showToast(t('Đã xóa thuật ngữ.', 'Deleted glossary term.'), 'success', 2500);
        await loadGlossary();
    } catch (err) {
        state.glossary.error = err?.message || t('Xóa thuật ngữ thất bại.', 'Failed to delete term.');
        render();
    }
}

async function importGlossaryFile(file) {
    if (!file) return;
    const gl = state.glossary;
    gl.importing = true;
    gl.error = '';
    gl.importSummary = null;
    render();

    try {
        const fd = new FormData();
        fd.append('project_id', state.projectId);
        fd.append('bidirectional', String(Boolean(gl.importBidirectional)));
        fd.append('file', file);
        const res = await apiJson('/translate/glossary/import', {
            method: 'POST',
            body: fd
        });
        gl.importSummary = res || {};
        showToast(
            t(
                `Nhập glossary: +${res?.imported_count || 0} mới, ${res?.updated_count || 0} cập nhật.`,
                `Glossary import: +${res?.imported_count || 0} new, ${res?.updated_count || 0} updated.`
            ),
            'success',
            3500
        );
        await loadGlossary();
    } catch (err) {
        gl.error = err?.message || t('Nhập tệp glossary thất bại.', 'Glossary import failed.');
        gl.importing = false;
        render();
    } finally {
        gl.importing = false;
    }
}

async function downloadGlossarySample(fmt) {
    const safeFmt = fmt === 'csv' ? 'csv' : 'xlsx';
    const params = new URLSearchParams({
        format: safeFmt,
        style: 'multilingual_ja_vi_en'
    });
    if (state.projectId) params.set('project_id', state.projectId);
    const fallbackName = safeFmt === 'csv'
        ? 'glossary_sample_ja_vi_en.csv'
        : 'glossary_sample_ja_vi_en.xlsx';

    try {
        const dlName = await authenticatedDownload(
            `/translate/glossary/sample?${params.toString()}`,
            fallbackName
        );
        showToast(`${t('Đã tải tệp mẫu glossary', 'Downloaded glossary sample')}: ${dlName}`, 'success', 2500);
    } catch (err) {
        showToast(err?.message || t('Tải tệp mẫu glossary thất bại.', 'Glossary sample download failed.'), 'error');
    }
}

async function exportGlossary(fmt) {
    const gl = state.glossary;
    const params = new URLSearchParams({
        project_id: state.projectId,
        format: fmt === 'json' ? 'json' : 'csv'
    });
    if (gl.filterSourceLang) params.set('source_lang', gl.filterSourceLang);
    if (gl.filterTargetLang) params.set('target_lang', gl.filterTargetLang);
    if (gl.filterDomainRole) params.set('domain_role', gl.filterDomainRole);

    try {
        const dlName = await authenticatedDownload(
            `/translate/glossary/export?${params.toString()}`,
            `glossary_${state.projectId}.${fmt === 'json' ? 'json' : 'csv'}`
        );
        showToast(`${t('Đã xuất glossary', 'Exported glossary')}: ${dlName}`, 'success', 2500);
    } catch (err) {
        showToast(err?.message || t('Xuất glossary thất bại.', 'Glossary export failed.'), 'error');
    }
}

function resetAutoExtractState() {
    const ae = state.glossary.autoExtract;
    ae.open = false;
    ae.loading = false;
    ae.approving = false;
    ae.approvingIdx = null;
    ae.error = '';
    ae.docsScanned = 0;
    ae.docKeysScanned = [];
    ae.skippedUnauthorized = 0;
    ae.existingSkipped = 0;
    ae.providerUsed = '';
    ae.modelUsed = '';
    ae.warnings = [];
    ae.candidates = [];
}

async function runGlossaryAutoExtract() {
    const gl = state.glossary;
    const ae = gl.autoExtract;
    if (ae.loading) return;

    ae.open = true;
    ae.loading = true;
    ae.error = '';
    ae.warnings = [];
    ae.candidates = [];
    render();

    const targetLang = gl.filterTargetLang || 'vi';
    try {
        const data = await apiJson('/translate/glossary/auto-extract', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                project_id: state.projectId,
                branch: state.branch || 'main',
                source_id: state.sourceId || '__default__',
                source_lang: 'auto',
                target_lang: targetLang,
                max_candidates: 40,
                use_llm: Boolean(ae.useLlm)
            })
        });

        const rawList = Array.isArray(data?.candidates) ? data.candidates : [];
        const effTargetLang = String(data?.target_lang || targetLang || 'vi');
        ae.docsScanned = Number(data?.docs_scanned ?? 0);
        ae.docKeysScanned = Array.isArray(data?.doc_keys_scanned) ? data.doc_keys_scanned : [];
        ae.skippedUnauthorized = Number(data?.skipped_unauthorized ?? 0);
        ae.existingSkipped = Number(data?.existing_glossary_skipped ?? 0);
        ae.providerUsed = String(data?.provider_used || 'local_offline_extractor');
        ae.modelUsed = String(data?.model_used || '');
        ae.warnings = Array.isArray(data?.warnings) ? data.warnings : [];
        ae.candidates = rawList.map((c, idx) => {
            const term = String(c?.term || c?.source_term || '').trim();
            const isDnt = Boolean(c?.do_not_translate);
            const sugVi = String(c?.suggested_vi || '').trim();
            const sugEn = String(c?.suggested_en || '').trim();
            const prefTarget = effTargetLang.toLowerCase().startsWith('en')
                ? (sugEn || sugVi)
                : (sugVi || sugEn);
            const candTargetLang = String(c?.suggested_target_lang || effTargetLang || 'vi');
            return {
                id: `cand_${idx}`,
                term,
                frequency: Number(c?.frequency ?? 1),
                doc_count: Number(c?.doc_count ?? 0),
                sample_context: String(c?.sample_context || ''),
                category: String(c?.category || ''),
                source_lang: String(c?.suggested_source_lang || 'auto'),
                target_lang: candTargetLang === 'auto' ? effTargetLang : candTargetLang,
                do_not_translate: isDnt,
                target_term: isDnt ? '' : prefTarget,
                context_note: String(c?.context_note || ''),
                selected: Boolean(isDnt || prefTarget),
                added: false,
                error: ''
            };
        }).filter((item) => Boolean(item.term));

        showToast(
            t(
                `Đã quét ${ae.docsScanned} tài liệu DMS: tìm thấy ${ae.candidates.length} đề xuất thuật ngữ.`,
                `Scanned ${ae.docsScanned} DMS doc(s): found ${ae.candidates.length} proposed glossary candidates.`
            ),
            ae.candidates.length ? 'success' : 'info',
            3500
        );
    } catch (err) {
        ae.error = err?.message || t('Quét đề xuất thuật ngữ từ DMS thất bại.', 'Auto-extract glossary from DMS failed.');
    } finally {
        ae.loading = false;
        render();
    }
}

function buildExtractedCandidatePayload(item) {
    const isDnt = Boolean(item?.do_not_translate);
    const tgt = String(item?.target_term || '').trim();
    if (!isDnt && !tgt) {
        return {
            error: t(
                'Nhập thuật ngữ đích hoặc bật DNT trước khi duyệt.',
                'Enter a target term or enable DNT before approving.'
            )
        };
    }
    const tgtLang = isDnt
        ? 'auto'
        : (item?.target_lang && item.target_lang !== 'auto' ? item.target_lang : 'vi');
    return {
        body: {
            project_id: state.projectId,
            source_term: String(item.term || '').trim(),
            target_term: isDnt ? '' : tgt,
            source_lang: isDnt ? 'auto' : (item?.source_lang || 'auto'),
            target_lang: tgtLang,
            do_not_translate: isDnt,
            context_note: String(item?.context_note || '').trim(),
            domain_role: 'general',
            case_sensitive: false
        }
    };
}

async function approveSingleExtractedCandidate(idx) {
    const ae = state.glossary.autoExtract;
    if (ae.approving || ae.approvingIdx !== null) return;
    const item = ae.candidates[idx];
    if (!item || item.added) return;

    const built = buildExtractedCandidatePayload(item);
    if (built.error) {
        item.error = built.error;
        render();
        return;
    }

    ae.approvingIdx = idx;
    item.error = '';
    render();

    try {
        await apiJson('/translate/glossary', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(built.body)
        });
        item.added = true;
        item.selected = false;
        item.error = '';
        showToast(
            t(`Đã duyệt thêm "${item.term}" vào Project Glossary.`, `Approved and added "${item.term}" to Project Glossary.`),
            'success',
            2500
        );
        await loadGlossary();
    } catch (err) {
        item.error = err?.message || t('Duyệt thêm thất bại.', 'Failed to add candidate.');
        render();
    } finally {
        ae.approvingIdx = null;
        render();
    }
}

async function approveSelectedExtractedCandidates() {
    const ae = state.glossary.autoExtract;
    if (ae.approving || ae.approvingIdx !== null) return;

    const targets = ae.candidates
        .map((item, idx) => ({ item, idx }))
        .filter(({ item }) => item.selected && !item.added);

    if (!targets.length) {
        showToast(
            t('Chưa chọn thuật ngữ đề xuất nào để duyệt thêm.', 'No proposed glossary candidates selected.'),
            'warning',
            2500
        );
        return;
    }

    ae.approving = true;
    ae.error = '';
    render();

    let addedCount = 0;
    let failedCount = 0;

    try {
        for (const { item } of targets) {
            const built = buildExtractedCandidatePayload(item);
            if (built.error) {
                item.error = built.error;
                failedCount += 1;
                continue;
            }
            try {
                await apiJson('/translate/glossary', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(built.body)
                });
                item.added = true;
                item.selected = false;
                item.error = '';
                addedCount += 1;
            } catch (err) {
                item.error = err?.message || t('Lưu thất bại.', 'Save failed.');
                failedCount += 1;
            }
        }

        if (addedCount > 0) {
            showToast(
                failedCount > 0
                    ? t(
                        `Đã duyệt thêm ${addedCount} thuật ngữ (${failedCount} mục cần kiểm tra lại).`,
                        `Added ${addedCount} glossary terms (${failedCount} need attention).`
                    )
                    : t(
                        `Đã duyệt thêm tất cả ${addedCount} thuật ngữ đã chọn vào Glossary.`,
                        `Approved and added all ${addedCount} selected terms to Glossary.`
                    ),
                failedCount > 0 ? 'warning' : 'success',
                3500
            );
            await loadGlossary();
        } else if (failedCount > 0) {
            ae.error = t(
                `Không thể duyệt thêm ${failedCount} mục đã chọn — vui lòng nhập thuật ngữ đích hoặc bật DNT cho từng dòng.`,
                `Could not approve ${failedCount} selected item(s) — enter a target term or enable DNT for each row.`
            );
        }
    } finally {
        ae.approving = false;
        render();
    }
}

export async function refreshHistory() {
    const h = state.history;
    h.loading = true;
    h.error = '';
    if (state.activeSubTab === 'glossary') render();

    try {
        const params = new URLSearchParams({
            project_id: state.projectId,
            limit: '50'
        });
        if (h.filterInputType) params.set('input_type', h.filterInputType);
        if (h.filterTargetLang) params.set('target_lang', h.filterTargetLang);

        const data = await apiJson(`/translate/jobs?${params.toString()}`);
        h.jobs = Array.isArray(data?.jobs) ? data.jobs : [];
    } catch (err) {
        h.error = err?.message || t('Không thể tải lịch sử dịch thuật.', 'Failed to load translation history.');
        h.jobs = [];
    } finally {
        h.loading = false;
        if (isTabActive()) render();
    }
    return h.jobs;
}

// =========================================================================
// Rendering Helpers (Strict PBWorkbench.escapeHTML, Zero Inline Handlers)
// =========================================================================

function renderTextSubTab() {
    const tx = state.text;
    const charCount = tx.sourceText.length;
    const isOver = charCount > MAX_TEXT_CHARS;
    const metaOrRes = tx.result || tx.meta;
    const jobSaveLocked = isJobSaveRestricted();

    let outputInner = `<span class="trs-output-empty">${esc(t('Bản dịch sẽ hiển thị trực tiếp tại đây (hỗ trợ stream theo từng đoạn).', 'Translated output will stream live here.'))}</span>`;
    if (tx.translatedText) {
        if (tx.viewMode === 'rendered' && tx.preserveMarkdown && PBWorkbench?.renderSafeMarkdown) {
            outputInner = PBWorkbench.renderSafeMarkdown(tx.translatedText);
        } else {
            outputInner = `<pre class="trs-output-raw">${esc(tx.translatedText)}</pre>`;
        }
    }

    const detectedSrc = metaOrRes?.detected_source_lang || (tx.sourceLang !== 'auto' ? tx.sourceLang : '');
    const targetLang = metaOrRes?.target_lang || tx.targetLang;
    const chunkCount = metaOrRes?.chunk_count ?? metaOrRes?.chunks_used ?? metaOrRes?.total_chunks ?? 0;
    const providerUsed = metaOrRes?.provider_used || '';
    const modelUsed = metaOrRes?.model_used || '';

    return `
        <div class="trs-section-stack">
            <div class="card trs-section-stack">
                <div class="trs-controls-bar">
                    <div class="trs-field">
                        <label for="trsTextSourceLang">${esc(t('Ngôn ngữ nguồn', 'Source Language'))}</label>
                        <select id="trsTextSourceLang" ${tx.streaming ? 'disabled' : ''}>
                            ${renderLangOptions(SOURCE_LANG_OPTIONS, tx.sourceLang)}
                        </select>
                    </div>
                    <button type="button" class="btn btn-secondary btn-sm" id="trsTextSwapLangBtn" title="${esc(t('Đảo ngôn ngữ', 'Swap languages'))}" ${tx.streaming ? 'disabled' : ''}>
                        <i class="fa-solid fa-right-left" aria-hidden="true"></i>
                    </button>
                    <div class="trs-field">
                        <label for="trsTextTargetLang">${esc(t('Ngôn ngữ đích', 'Target Language'))}</label>
                        <select id="trsTextTargetLang" ${tx.streaming ? 'disabled' : ''}>
                            ${renderLangOptions(TARGET_LANG_OPTIONS, tx.targetLang)}
                        </select>
                    </div>
                    <div class="trs-field trs-field-grow">
                        <label for="trsTextTone">${esc(t('Văn phong / Ngữ cảnh', 'Tone Preset'))}</label>
                        <select id="trsTextTone" ${tx.streaming ? 'disabled' : ''}>
                            ${renderSelectOptions(TONE_OPTIONS, tx.tonePreset)}
                        </select>
                    </div>
                    <div class="trs-actions-row">
                        <button type="button" class="btn btn-primary" id="trsTextRunBtn" ${tx.streaming || isOver ? 'disabled' : ''}>
                            <i class="fa-solid fa-language" aria-hidden="true"></i>
                            ${esc(tx.streaming ? t('Đang dịch...', 'Translating...') : t('Dịch ngay', 'Translate'))}
                        </button>
                        ${tx.streaming ? `
                            <button type="button" class="btn btn-danger btn-sm" id="trsTextCancelBtn">
                                <i class="fa-solid fa-stop" aria-hidden="true"></i>
                                ${esc(t('Hủy', 'Cancel'))}
                            </button>
                        ` : ''}
                    </div>
                </div>

                <div class="trs-toggles">
                    <label class="trs-toggle-label">
                        <input type="checkbox" id="trsTextUseGlossary" ${tx.useGlossary ? 'checked' : ''} ${tx.streaming ? 'disabled' : ''}>
                        ${esc(t('Áp dụng Project Glossary & DNT', 'Apply Project Glossary & DNT'))}
                    </label>
                    <label class="trs-toggle-label">
                        <input type="checkbox" id="trsTextPreserveMd" ${tx.preserveMarkdown ? 'checked' : ''} ${tx.streaming ? 'disabled' : ''}>
                        ${esc(t('Giữ nguyên Markdown, Code & URL', 'Preserve Markdown, Code & URLs'))}
                    </label>
                    <label class="trs-toggle-label" title="${esc(jobSaveLocked ? t('Vai trò chỉ đọc không thể lưu lịch sử job', 'Read-only role cannot persist job history') : '')}">
                        <input type="checkbox" id="trsTextSaveJob" ${tx.saveJob && !jobSaveLocked ? 'checked' : ''} ${tx.streaming || jobSaveLocked ? 'disabled' : ''}>
                        ${esc(t('Lưu vào lịch sử dịch', 'Save to Job History'))}
                    </label>
                </div>
            </div>

            ${tx.error ? `
                <div class="trs-banner trs-banner-danger" role="alert">
                    <div class="trs-banner-icon"><i class="fa-solid fa-circle-xmark" aria-hidden="true"></i></div>
                    <div class="trs-banner-body"><strong>${esc(tx.error)}</strong></div>
                </div>
            ` : ''}

            ${tx.stoppedByUser ? `
                <div class="trs-banner trs-banner-info" role="status">
                    <div class="trs-banner-icon"><i class="fa-solid fa-circle-pause" aria-hidden="true"></i></div>
                    <div class="trs-banner-body">${esc(t('Đã dừng luồng dịch theo yêu cầu người dùng.', 'Translation stream cancelled by user.'))}</div>
                </div>
            ` : ''}

            ${renderOfflineBannerHtml(metaOrRes)}
            ${renderWarningsHtml(tx.result?.warnings)}

            ${metaOrRes ? `
                <div class="trs-meta-strip">
                    ${detectedSrc ? `<span class="trs-badge trs-badge-brand">${esc(detectedSrc.toUpperCase())} &rarr; ${esc(String(targetLang || '').toUpperCase())}</span>` : ''}
                    ${tx.streaming ? `<span class="trs-badge trs-badge-info" id="trsStreamProgressBadge">${esc(t('Đang dịch đoạn', 'Streaming chunk'))} ${Math.min(tx.chunkIndex + 1, Math.max(1, tx.totalChunks))} / ${Math.max(1, tx.totalChunks)}</span>` : ''}
                    ${chunkCount ? `<span class="trs-badge">${esc(t('Đoạn', 'Chunks'))}: ${esc(String(chunkCount))}</span>` : ''}
                    ${renderGlossaryComplianceBadgeHtml(metaOrRes, { streaming: tx.streaming })}
                    ${providerUsed ? `<span class="trs-badge ${isOfflineResult(metaOrRes) ? 'trs-badge-warn' : 'trs-badge-ok'}">${esc(providerUsed)}${modelUsed ? ` · ${esc(modelUsed)}` : ''}</span>` : ''}
                </div>
                ${!tx.streaming ? renderGlossaryComplianceDetailsHtml(metaOrRes) : ''}
            ` : ''}

            <div class="trs-split-grid">
                <div class="card trs-pane">
                    <div class="trs-pane-head">
                        <span class="trs-pane-title">${esc(t('Văn bản gốc', 'Source Text'))}</span>
                        <div class="trs-actions-row">
                            <span class="trs-char-counter ${isOver ? 'is-over' : ''}" id="trsTextCharCounter">${esc(charCount.toLocaleString())} / ${esc(MAX_TEXT_CHARS.toLocaleString())}</span>
                            <button type="button" class="btn btn-secondary btn-sm" id="trsTextClearBtn" ${tx.streaming || !tx.sourceText ? 'disabled' : ''}>
                                ${esc(t('Xóa', 'Clear'))}
                            </button>
                        </div>
                    </div>
                    <textarea id="trsTextSourceInput" class="trs-textarea" placeholder="${esc(t('Nhập hoặc dán văn bản / Markdown cần dịch (Ctrl + Enter để dịch)...', 'Enter or paste text / Markdown to translate (Ctrl + Enter to run)...'))}" ${tx.streaming ? 'readonly' : ''}>${esc(tx.sourceText)}</textarea>
                </div>

                <div class="card trs-pane">
                    <div class="trs-pane-head">
                        <span class="trs-pane-title">${esc(t('Bản dịch', 'Translated Output'))}</span>
                        <div class="trs-actions-row">
                            <button type="button" class="btn btn-secondary btn-sm" id="trsTextToggleViewBtn" ${!tx.translatedText ? 'disabled' : ''}>
                                ${esc(tx.viewMode === 'rendered' ? t('Xem dạng Raw', 'View Raw') : t('Xem Markdown', 'View Rendered'))}
                            </button>
                            <button type="button" class="btn btn-secondary btn-sm" id="trsTextCopyBtn" ${!tx.translatedText ? 'disabled' : ''}>
                                <i class="fa-regular fa-copy" aria-hidden="true"></i>
                                ${esc(t('Sao chép', 'Copy'))}
                            </button>
                            <button type="button" class="btn btn-secondary btn-sm" id="trsTextDownloadBtn" ${!tx.translatedText ? 'disabled' : ''}>
                                <i class="fa-solid fa-download" aria-hidden="true"></i>
                                ${esc(t('Tải .md', 'Download'))}
                            </button>
                        </div>
                    </div>
                    <div class="trs-output-box" id="trsTextOutputBox">${outputInner}</div>
                </div>
            </div>
        </div>
    `;
}

function renderFileSubTab() {
    const f = state.file;
    const res = f.result;
    const jobSaveLocked = isJobSaveRestricted();
    const files = f.selectedFiles.length
        ? f.selectedFiles
        : (f.selectedFile ? [f.selectedFile] : []);
    const batchMode = isBatchFileSelection(files);
    const totalSelectedBytes = files.reduce((sum, item) => sum + Number(item?.size || 0), 0);
    const isBatchResult = Boolean(
        res && (res._isBatch || res.input_type === 'batch' || Array.isArray(res.file_results))
    );

    const statusBadgeClass = (st, offline) => {
        const s = String(st || '').toLowerCase();
        if (s === 'failed') return 'trs-badge-danger';
        if (s === 'partial' || offline) return 'trs-badge-warn';
        if (s === 'completed') return 'trs-badge-ok';
        return 'trs-badge-info';
    };

    return `
        <div class="trs-section-stack">
            <div class="card trs-section-stack">
                <div class="trs-dropzone" id="trsFileDropzone" role="button" tabindex="0" aria-label="${esc(t('Chọn hoặc kéo thả một hoặc nhiều tệp / gói ZIP cần dịch', 'Select or drop one or more files / a ZIP archive to translate'))}">
                    <div class="trs-dropzone-icon"><i class="fa-solid ${batchMode ? 'fa-file-zipper' : 'fa-file-arrow-up'}" aria-hidden="true"></i></div>
                    ${batchMode ? `
                        <span class="trs-badge trs-badge-brand" id="trsBatchModePill">
                            <i class="fa-solid fa-boxes-stacked" aria-hidden="true"></i>
                            ${esc(t('Chế độ dịch hàng loạt (Batch ZIP)', 'Batch Translation Mode (Batch ZIP)'))}
                        </span>
                    ` : ''}
                    ${files.length === 1 ? `
                        <div class="trs-dropzone-file">${esc(files[0].name)} (${esc(formatBytes(files[0].size))})</div>
                        <div class="trs-dropzone-hint">${esc(t('Nhấn để chọn thêm/thay thế tệp hoặc kéo thả nhiều tệp / tệp .zip vào đây', 'Click to browse or drop multiple files / a .zip archive here'))}</div>
                    ` : files.length > 1 ? `
                        <div class="trs-dropzone-file">${esc(t(`Đã chọn ${files.length} tệp`, `${files.length} files selected`))} (${esc(formatBytes(totalSelectedBytes))})</div>
                        <div class="trs-dropzone-hint">${esc(t('Nhấn để chọn thêm tệp hoặc kéo thả thêm vào hàng đợi dịch hàng loạt', 'Click to add more files or drop additional files into the batch queue'))}</div>
                    ` : `
                        <div class="trs-dropzone-file">${esc(t('Kéo thả một hoặc nhiều tệp / tệp .zip vào đây hoặc nhấn để chọn', 'Drag & drop one or more files / a .zip archive here or click to browse'))}</div>
                        <div class="trs-dropzone-hint">${esc(t('Hỗ trợ giữ nguyên định dạng:', 'Format-preserving support:'))} ${esc(ALLOWED_FILE_INPUT_EXTENSIONS.join(', '))}</div>
                    `}
                    <input type="file" id="trsFileInput" class="trs-hidden-input" multiple accept="${esc(ALLOWED_FILE_INPUT_EXTENSIONS.join(','))}">
                </div>

                ${files.length > 0 ? `
                    <div class="trs-section-stack" style="gap:0.45rem;">
                        <div class="trs-pane-head">
                            <div class="trs-meta-strip">
                                <span class="trs-pane-title">${esc(t('Danh sách tệp đã chọn', 'Selected Files'))} (${esc(String(files.length))})</span>
                                <span class="trs-badge">${esc(formatBytes(totalSelectedBytes))}</span>
                                ${batchMode ? `<span class="trs-badge trs-badge-info">${esc(t('Đóng gói kết quả thành .zip kèm manifest.json', 'Packages translated outputs into .zip + manifest.json'))}</span>` : ''}
                            </div>
                            <button type="button" class="btn btn-secondary btn-sm" id="trsFileClearAllBtn" ${f.loading ? 'disabled' : ''}>
                                <i class="fa-solid fa-trash-can" aria-hidden="true"></i>
                                ${esc(t('Xóa danh sách', 'Clear List'))}
                            </button>
                        </div>
                        <div class="trs-file-list" id="trsFileSelectedList">
                            ${files.map((item, idx) => `
                                <div class="trs-file-item">
                                    <div class="trs-file-item-meta">
                                        <i class="fa-regular ${getFileExtLower(item.name) === '.zip' ? 'fa-file-zipper' : 'fa-file-lines'}" aria-hidden="true"></i>
                                        <span class="trs-file-item-name" title="${esc(item.name)}">${esc(item.name)}</span>
                                        <span class="trs-badge">${esc(formatBytes(item.size))}</span>
                                    </div>
                                    <button type="button" class="btn btn-secondary btn-sm" data-trs-file-remove="${esc(String(idx))}" aria-label="${esc(t('Bỏ tệp này', 'Remove this file'))}" ${f.loading ? 'disabled' : ''}>
                                        <i class="fa-solid fa-xmark" aria-hidden="true"></i>
                                    </button>
                                </div>
                            `).join('')}
                        </div>
                    </div>
                ` : ''}

                <div class="trs-controls-bar">
                    <div class="trs-field">
                        <label for="trsFileSourceLang">${esc(t('Ngôn ngữ nguồn', 'Source Language'))}</label>
                        <select id="trsFileSourceLang" ${f.loading ? 'disabled' : ''}>
                            ${renderLangOptions(SOURCE_LANG_OPTIONS, f.sourceLang)}
                        </select>
                    </div>
                    <div class="trs-field">
                        <label for="trsFileTargetLang">${esc(t('Ngôn ngữ đích', 'Target Language'))}</label>
                        <select id="trsFileTargetLang" ${f.loading ? 'disabled' : ''}>
                            ${renderLangOptions(TARGET_LANG_OPTIONS, f.targetLang)}
                        </select>
                    </div>
                    <div class="trs-field trs-field-grow">
                        <label for="trsFileOutputMode">${esc(t('Chế độ xuất tệp', 'Output Mode'))}</label>
                        <select id="trsFileOutputMode" ${f.loading ? 'disabled' : ''}>
                            ${renderSelectOptions(OUTPUT_MODE_OPTIONS, f.outputMode)}
                        </select>
                    </div>
                    <div class="trs-field trs-field-grow">
                        <label for="trsFileTone">${esc(t('Văn phong', 'Tone Preset'))}</label>
                        <select id="trsFileTone" ${f.loading ? 'disabled' : ''}>
                            ${renderSelectOptions(TONE_OPTIONS, f.tonePreset)}
                        </select>
                    </div>
                    <button type="button" class="btn btn-primary" id="trsFileRunBtn" ${f.loading || !files.length ? 'disabled' : ''}>
                        <i class="fa-solid ${batchMode ? 'fa-file-zipper' : 'fa-file-export'}" aria-hidden="true"></i>
                        ${esc(f.loading
                            ? (batchMode ? t('Đang dịch hàng loạt...', 'Translating Batch...') : t('Đang dịch tệp...', 'Translating File...'))
                            : (batchMode ? t('Dịch hàng loạt (Batch ZIP)', 'Translate Batch (ZIP)') : t('Dịch tệp', 'Translate File'))
                        )}
                    </button>
                </div>

                <div class="trs-toggles">
                    <label class="trs-toggle-label">
                        <input type="checkbox" id="trsFileUseGlossary" ${f.useGlossary ? 'checked' : ''} ${f.loading ? 'disabled' : ''}>
                        ${esc(t('Áp dụng Project Glossary', 'Apply Project Glossary'))}
                    </label>
                    <label class="trs-toggle-label">
                        <input type="checkbox" id="trsFileTranslateHeaders" ${f.translateHeaders ? 'checked' : ''} ${f.loading ? 'disabled' : ''}>
                        ${esc(t('Dịch tiêu đề cột (.xlsx / .csv)', 'Translate Headers (.xlsx / .csv)'))}
                    </label>
                    <label class="trs-toggle-label">
                        <input type="checkbox" id="trsFileBackgroundCheck" ${f.background ? 'checked' : ''} ${f.loading ? 'disabled' : ''}>
                        ${esc(t('Chạy nền (không khóa màn hình, có thể dừng)', 'Run in background (non-blocking, cancellable)'))}
                    </label>
                    ${!batchMode ? `
                        <label class="trs-toggle-label" title="${esc(jobSaveLocked ? t('Vai trò chỉ đọc không thể lưu tệp kết quả trên máy chủ', 'Read-only role cannot persist file artifacts') : '')}">
                            <input type="checkbox" id="trsFileSaveJob" ${f.saveJob && !jobSaveLocked ? 'checked' : ''} ${f.loading || jobSaveLocked ? 'disabled' : ''}>
                            ${esc(t('Lưu tệp kết quả để tải xuống', 'Persist Artifact for Download'))}
                        </label>
                    ` : `
                        <span class="trs-badge ${jobSaveLocked ? 'trs-badge-warn' : 'trs-badge-info'}">
                            <i class="fa-solid fa-box-archive" aria-hidden="true"></i>
                            ${esc(jobSaveLocked
                                ? t('Cần quyền Collaborator để chạy dịch hàng loạt', 'Requires Collaborator role for batch translation')
                                : t('Gói ZIP kết quả được tự động lưu để tải xuống', 'Output ZIP package is automatically persisted for download')
                            )}
                        </span>
                    `}
                </div>
            </div>

            ${renderBgJobsBarContainer('trsFileJobsBar', 'file')}

            ${f.error ? `
                <div class="trs-banner trs-banner-danger" role="alert">
                    <div class="trs-banner-icon"><i class="fa-solid fa-circle-xmark" aria-hidden="true"></i></div>
                    <div class="trs-banner-body"><strong>${esc(f.error)}</strong></div>
                </div>
            ` : ''}

            ${res && isBatchResult ? `
                ${renderOfflineBannerHtml(res)}
                ${renderWarningsHtml(res.warnings)}

                <div class="card trs-section-stack">
                    <div class="trs-pane-head">
                        <div class="trs-meta-strip">
                            <span class="trs-badge trs-badge-brand">
                                <i class="fa-solid fa-file-zipper" aria-hidden="true"></i>
                                ${esc(res.output_filename || 'translated_batch.zip')}
                            </span>
                            <span class="trs-badge ${statusBadgeClass(res.status, res.is_partial_offline)}">
                                ${esc(t('Thành công', 'Succeeded'))}: ${esc(String(res.succeeded_files ?? 0))} / ${esc(String(res.total_files ?? (Array.isArray(res.file_results) ? res.file_results.length : 0)))}
                            </span>
                            ${Number(res.failed_files || 0) > 0 ? `<span class="trs-badge trs-badge-danger">${esc(t('Lỗi', 'Failed'))}: ${esc(String(res.failed_files))}</span>` : ''}
                            ${renderGlossaryComplianceBadgeHtml(res)}
                            <span class="trs-badge">${esc(formatBytes(res.output_size_bytes || 0))}</span>
                            <span class="trs-badge ${isOfflineResult(res) ? 'trs-badge-warn' : 'trs-badge-ok'}">${esc(res.provider_used || 'local')}</span>
                        </div>
                        ${res.job_id ? `
                            <button type="button" class="btn btn-primary btn-sm" id="trsFileDownloadBtn" ${f.downloading ? 'disabled' : ''}>
                                <i class="fa-solid fa-file-zipper" aria-hidden="true"></i>
                                ${esc(f.downloading ? t('Đang tải gói ZIP...', 'Downloading ZIP...') : t('Tải xuống gói ZIP đã dịch', 'Download Translated ZIP Package'))}
                            </button>
                        ` : ''}
                    </div>
                    ${renderGlossaryComplianceDetailsHtml(res)}

                    ${Array.isArray(res.skipped_entries) && res.skipped_entries.length ? `
                        <div class="trs-banner trs-banner-info" role="status">
                            <div class="trs-banner-icon"><i class="fa-solid fa-circle-info" aria-hidden="true"></i></div>
                            <div class="trs-banner-body">
                                <strong>${esc(t('Các tệp trong ZIP không được hỗ trợ nên đã bỏ qua', 'Unsupported ZIP entries skipped'))} (${esc(String(res.skipped_entries.length))}):</strong>
                                <span>${esc(res.skipped_entries.join(', '))}</span>
                            </div>
                        </div>
                    ` : ''}

                    <div class="trs-table-wrap">
                        <table class="trs-table" id="trsBatchResultsTable">
                            <thead>
                                <tr>
                                    <th>${esc(t('Tên tệp', 'Filename'))}</th>
                                    <th>${esc(t('Trạng thái', 'Status'))}</th>
                                    <th>${esc(t('Thuật ngữ Glossary', 'Glossary Terms'))}</th>
                                    <th>${esc(t('Cảnh báo / Lỗi', 'Warnings / Notes'))}</th>
                                </tr>
                            </thead>
                            <tbody>
                                ${Array.isArray(res.file_results) && res.file_results.length ? res.file_results.map((row) => {
                                    const fname = row.source_path || row.filename || row.output_path || '—';
                                    const rowWarnings = Array.isArray(row.warnings) ? row.warnings.filter(Boolean) : [];
                                    const notes = [
                                        ...(row.error ? [String(row.error)] : []),
                                        ...rowWarnings.map((w) => formatWarningLabel(w))
                                    ];
                                    return `
                                        <tr>
                                            <td>
                                                <strong>${esc(fname)}</strong>
                                                ${row.output_path ? `<div style="font-size:0.74rem;color:var(--text-muted);">&rarr; ${esc(row.output_path)}</div>` : ''}
                                            </td>
                                            <td>
                                                <span class="trs-badge ${statusBadgeClass(row.status, row.is_partial_offline)}">
                                                    ${esc(row.status || 'completed')}
                                                </span>
                                            </td>
                                            <td>
                                                ${renderGlossaryComplianceBadgeHtml(row)}
                                                ${renderGlossaryComplianceDetailsHtml(row)}
                                            </td>
                                            <td>
                                                ${notes.length
                                                    ? `<ul class="trs-warnings-list">${notes.map((n) => `<li>${esc(n)}</li>`).join('')}</ul>`
                                                    : `<span style="color:var(--text-muted);">—</span>`}
                                            </td>
                                        </tr>
                                    `;
                                }).join('') : `
                                    <tr><td colspan="4">${esc(t('Không có chi tiết tệp nào.', 'No per-file results returned.'))}</td></tr>
                                `}
                            </tbody>
                        </table>
                    </div>
                </div>
            ` : res ? `
                ${renderOfflineBannerHtml(res)}
                ${renderWarningsHtml(res.warnings)}

                <div class="card trs-section-stack">
                    <div class="trs-pane-head">
                        <div class="trs-meta-strip">
                            <span class="trs-badge trs-badge-brand">${esc(res.output_filename || 'translated')}</span>
                            <span class="trs-badge">${esc(String(res.detected_source_lang || '?').toUpperCase())} &rarr; ${esc(String(res.target_lang || '').toUpperCase())}</span>
                            <span class="trs-badge">${esc(t('Chế độ', 'Mode'))}: ${esc(res.output_mode || 'replace')}</span>
                            <span class="trs-badge">${esc(t('Đoạn', 'Chunks'))}: ${esc(String(res.chunk_count ?? 1))}</span>
                            ${renderGlossaryComplianceBadgeHtml(res)}
                            <span class="trs-badge">${esc(formatBytes(res.output_size_bytes || 0))}</span>
                            <span class="trs-badge ${isOfflineResult(res) ? 'trs-badge-warn' : 'trs-badge-ok'}">${esc(res.provider_used || 'local')}</span>
                        </div>
                        ${res.job_id ? `
                            <button type="button" class="btn btn-primary btn-sm" id="trsFileDownloadBtn" ${f.downloading ? 'disabled' : ''}>
                                <i class="fa-solid fa-download" aria-hidden="true"></i>
                                ${esc(f.downloading ? t('Đang tải...', 'Downloading...') : t('Tải tệp đã dịch', 'Download Translated File'))}
                            </button>
                        ` : `
                            <span class="trs-badge trs-badge-warn">${esc(t('Chưa lưu artifact (bật Lưu tệp kết quả để tải)', 'Artifact not persisted (enable Persist Artifact to download)'))}</span>
                        `}
                    </div>
                    ${renderGlossaryComplianceDetailsHtml(res)}

                    <div class="trs-split-grid">
                        <div class="trs-pane">
                            <span class="trs-pane-title">${esc(t('Xem trước bản gốc', 'Source Preview'))}</span>
                            <div class="trs-preview-box">${esc(res.preview_source || t('(Không có bản xem trước)', '(No preview)'))}</div>
                        </div>
                        <div class="trs-pane">
                            <span class="trs-pane-title">${esc(t('Xem trước bản dịch', 'Translated Preview'))}</span>
                            <div class="trs-preview-box">${esc(res.preview_translated || t('(Không có bản xem trước)', '(No preview)'))}</div>
                        </div>
                    </div>
                </div>
            ` : ''}
        </div>
    `;
}

function isDmsDocStale(doc) {
    const dk = String(doc?.doc_key || '').trim();
    if (!dk) return false;
    return state.dms.staleDocMap.has(dk) || Boolean(doc?.is_translation_stale);
}

function formatDmsDocOptionLabel(d) {
    const dk = String(d?.doc_key || '');
    const title = String(d?.title || dk);
    const ver = d?.active_version || d?.latest_version || '';
    const base = ver ? `${title} (${dk} · ${ver})` : `${title} (${dk})`;
    if (isDmsDocStale(d)) {
        return `${base} ${t('[CẦN CẬP NHẬT]', '[STALE]')}`;
    }
    return base;
}

function renderDmsStaleBanner(writeLocked) {
    const dms = state.dms;
    const staleList = Array.isArray(dms.staleDocs) ? [...dms.staleDocs] : [];
    const selectedDocObj = dms.docs.find((d) => String(d?.doc_key || '') === dms.docKey);
    if (selectedDocObj && selectedDocObj.is_translation_stale && !dms.staleDocMap.has(dms.docKey)) {
        staleList.unshift({
            doc_key: String(selectedDocObj.doc_key || ''),
            title: String(selectedDocObj.title || selectedDocObj.doc_key || ''),
            version: String(selectedDocObj.active_version || selectedDocObj.latest_version || ''),
            language: String(selectedDocObj.language || ''),
            translation_source_ref: String(selectedDocObj.translation_source_ref || ''),
            source_doc_key: String(selectedDocObj.translation_source_ref || '').split(':')[0] || '',
            source_old_version: String(selectedDocObj.translation_source_ref || '').split(':').slice(1).join(':') || '',
            source_latest_version: 'latest'
        });
    }
    if (!staleList.length) return '';

    return `
        <div class="trs-stale-banner" id="trsDmsStaleBanner" role="region" aria-label="${esc(t('Cảnh báo bản dịch liên kết lỗi thời', 'Stale Linked Translations Warning'))}">
            <div class="trs-pane-head">
                <div class="trs-meta-strip">
                    <i class="fa-solid fa-triangle-exclamation" aria-hidden="true"></i>
                    <strong>${esc(t('Phát hiện bản dịch liên kết đã lỗi thời (Stale Linked Translations)', 'Stale Linked Translations Detected'))}</strong>
                    <span class="trs-badge trs-badge-warn">${esc(String(staleList.length))}</span>
                </div>
                <span style="font-size:0.77rem;color:var(--text-primary);">
                    ${esc(t('Tài liệu gốc đã cập nhật phiên bản mới — dịch bù Delta chỉ dịch lại các phần thay đổi (0 LLM cho phần không đổi).', 'Source document has a newer version — Smart Delta Re-Translation reuses unchanged sections verbatim with 0 LLM calls.'))}
                </span>
            </div>
            <div class="trs-stale-list">
                ${staleList.map((item) => {
                    const dk = String(item.doc_key || '');
                    const srcDk = String(item.source_doc_key || '');
                    const oldVer = String(item.source_old_version || '?');
                    const latestVer = String(item.source_latest_version || 'latest');
                    const isSelected = dk === dms.docKey;
                    const isSyncRunning = dms.deltaRunningDocKey === dk;
                    const isBgRunning = isDeltaBgRunningForDoc(dk);
                    const isBusy = isSyncRunning || isBgRunning || Boolean(dms.deltaRunningDocKey);
                    return `
                        <div class="trs-stale-item${isSelected ? ' is-selected' : ''}">
                            <div style="display:flex;flex-direction:column;gap:0.2rem;min-width:0;">
                                <div class="trs-meta-strip">
                                    <code>${esc(dk)}</code>
                                    ${item.version ? `<span class="trs-badge">${esc(item.version)}</span>` : ''}
                                    ${item.language ? `<span class="trs-badge trs-badge-info">${esc(String(item.language).toUpperCase())}</span>` : ''}
                                    <span class="trs-badge trs-badge-warn">${esc(t('[CẦN CẬP NHẬT]', '[STALE]'))}</span>
                                </div>
                                <div class="trs-stale-lineage">
                                    &larr; <code>${esc(srcDk)}</code>: <strong>${esc(oldVer)}</strong> &rarr; <strong>${esc(latestVer)}</strong>
                                </div>
                            </div>
                            <button type="button"
                                class="btn btn-primary btn-sm"
                                data-trs-delta-doc="${esc(dk)}"
                                title="${esc(writeLocked ? t('Cần quyền doc:write để dịch bù Delta', 'Requires doc:write to run Delta re-translation') : t('Dịch bù chỉ phần thay đổi từ tài liệu gốc', 'Incrementally re-translate only changed units'))}"
                                ${writeLocked || isBusy ? 'disabled' : ''}>
                                <i class="fa-solid fa-bolt" aria-hidden="true"></i>
                                ${esc(isSyncRunning || isBgRunning
                                    ? t('Đang dịch bù Delta...', 'Running Delta...')
                                    : t('Dịch bù phần thay đổi (Delta)', 'Delta Re-Translate')
                                )}
                            </button>
                        </div>
                    `;
                }).join('')}
            </div>
        </div>
    `;
}

function renderDeltaSavingsSummaryCard() {
    const delta = state.dms.deltaResult;
    if (!delta || typeof delta !== 'object') return '';
    const reused = Number(delta.reused_units ?? 0);
    const retranslated = Number(delta.retranslated_units ?? 0);
    const totalUnits = Number(delta.total_units ?? (reused + retranslated));
    const savingsPct = Number(delta.llm_savings_pct ?? 0);
    const newVer = String(delta.saved_doc_version || '—');
    const tDocKey = String(delta.translated_doc_key || delta.saved_doc_key || '');
    const srcDocKey = String(delta.source_doc_key || '');
    const fromVer = String(delta.from_source_version || '');
    const toVer = String(delta.to_source_version || '');
    const removedUnits = Number(delta.removed_units ?? 0);

    return `
        <div class="trs-delta-card" id="trsDmsDeltaSummaryCard" role="status">
            <div class="trs-pane-head">
                <div class="trs-meta-strip">
                    <i class="fa-solid fa-circle-check" aria-hidden="true"></i>
                    <strong>${esc(t('Tóm tắt Tiết kiệm Dịch bù Delta (Delta Savings Summary)', 'Smart Delta Re-Translation Savings Summary'))}</strong>
                    ${tDocKey ? `<code>${esc(tDocKey)}</code>` : ''}
                    ${srcDocKey ? `<span class="trs-badge">${esc(srcDocKey)}: ${esc(fromVer || '?')} &rarr; ${esc(toVer || 'latest')}</span>` : ''}
                </div>
                <button type="button" class="btn btn-secondary btn-sm" id="trsDmsDeltaSummaryCloseBtn" aria-label="${esc(t('Đóng tóm tắt', 'Close summary'))}">
                    <i class="fa-solid fa-xmark" aria-hidden="true"></i>
                </button>
            </div>
            <div class="trs-delta-kpis">
                <div class="trs-delta-kpi">
                    <div class="trs-delta-kpi-label">${esc(t('Tái sử dụng nguyên bản', 'Reused Verbatim'))}</div>
                    <div class="trs-delta-kpi-val">${esc(String(reused))}</div>
                    <div class="trs-delta-kpi-sub">${esc(t('đoạn (0 lượt gọi LLM)', 'units (0 LLM calls)'))}</div>
                </div>
                <div class="trs-delta-kpi">
                    <div class="trs-delta-kpi-label">${esc(t('Dịch lại phần thay đổi', 'Re-Translated Units'))}</div>
                    <div class="trs-delta-kpi-val">${esc(String(retranslated))}</div>
                    <div class="trs-delta-kpi-sub">${esc(t(`trên tổng ${totalUnits} đoạn`, `of ${totalUnits} total units`))}${removedUnits > 0 ? ` · ${esc(String(removedUnits))} ${esc(t('đã xóa', 'removed'))}` : ''}</div>
                </div>
                <div class="trs-delta-kpi">
                    <div class="trs-delta-kpi-label">${esc(t('Tiết kiệm token LLM', 'LLM Tokens Saved'))}</div>
                    <div class="trs-delta-kpi-val">${esc(String(savingsPct))}%</div>
                    <div class="trs-delta-kpi-sub">${esc(t('so với dịch lại toàn bộ', 'vs full re-translation'))}</div>
                </div>
                <div class="trs-delta-kpi">
                    <div class="trs-delta-kpi-label">${esc(t('Phiên bản DMS mới', 'New Saved Version'))}</div>
                    <div class="trs-delta-kpi-val">${esc(newVer)}</div>
                    <div class="trs-delta-kpi-sub">${esc(delta.translation_source_ref || '')}</div>
                </div>
            </div>
        </div>
    `;
}

function renderDmsSubTab() {
    const dms = state.dms;
    const res = dms.result;
    const writeLocked = isWriteRestricted();
    const filterNeedle = dms.docFilter.trim().toLowerCase();
    const filteredDocs = filterNeedle
        ? dms.docs.filter((d) => (
            String(d.doc_key || '').toLowerCase().includes(filterNeedle)
            || String(d.title || '').toLowerCase().includes(filterNeedle)
        ))
        : dms.docs;

    const docOptions = filteredDocs.length
        ? filteredDocs.map((d) => {
            const dk = String(d.doc_key || '');
            const label = formatDmsDocOptionLabel(d);
            return `<option value="${esc(dk)}"${dk === dms.docKey ? ' selected' : ''}>${esc(label)}</option>`;
        }).join('')
        : `<option value="">${esc(dms.docsLoading ? t('Đang tải tài liệu...', 'Loading documents...') : t('Chưa có tài liệu DMS nào', 'No DMS documents available'))}</option>`;

    const versionOptions = [
        `<option value="latest"${dms.version === 'latest' ? ' selected' : ''}>${esc(t('Mới nhất (latest)', 'Latest active version'))}</option>`,
        ...dms.versions.map((v) => {
            const ver = String(v.version || '');
            const status = v.status ? ` [${v.status}]` : '';
            return `<option value="${esc(ver)}"${ver === dms.version ? ' selected' : ''}>${esc(ver)}${esc(status)}</option>`;
        })
    ].join('');

    let dmsOutputHtml = '';
    if (res && typeof res.translated_markdown === 'string') {
        if (dms.viewMode === 'rendered' && PBWorkbench?.renderSafeMarkdown) {
            dmsOutputHtml = PBWorkbench.renderSafeMarkdown(res.translated_markdown);
        } else {
            dmsOutputHtml = `<pre class="trs-output-raw">${esc(res.translated_markdown)}</pre>`;
        }
    }

    const suggestedKey = dms.docKey ? `${dms.docKey}_${String(dms.targetLang || 'vi').toLowerCase()}` : '';

    return `
        <div class="trs-section-stack">
            ${renderDmsStaleBanner(writeLocked)}

            <div class="card trs-section-stack">
                <div class="trs-controls-bar">
                    <div class="trs-field">
                        <label for="trsDmsDocFilter">${esc(t('Lọc tài liệu', 'Filter Documents'))}</label>
                        <input type="text" id="trsDmsDocFilter" value="${esc(dms.docFilter)}" placeholder="${esc(t('Tìm doc_key / tiêu đề...', 'Search doc_key / title...'))}">
                    </div>
                    <div class="trs-field trs-field-grow">
                        <label for="trsDmsDocSelect">${esc(t('Tài liệu DMS', 'DMS Document'))}</label>
                        <select id="trsDmsDocSelect" ${dms.loading || dms.docsLoading ? 'disabled' : ''}>
                            ${docOptions}
                        </select>
                    </div>
                    <div class="trs-field">
                        <label for="trsDmsVersionSelect">${esc(t('Phiên bản', 'Version'))}</label>
                        <select id="trsDmsVersionSelect" ${dms.loading || dms.versionsLoading ? 'disabled' : ''}>
                            ${versionOptions}
                        </select>
                    </div>
                    <button type="button" class="btn btn-secondary btn-sm" id="trsDmsReloadDocsBtn" ${dms.docsLoading ? 'disabled' : ''}>
                        <i class="fa-solid fa-rotate-right" aria-hidden="true"></i>
                        ${esc(t('Tải lại', 'Reload'))}
                    </button>
                </div>

                <div class="trs-controls-bar">
                    <div class="trs-field">
                        <label for="trsDmsSourceLang">${esc(t('Ngôn ngữ nguồn', 'Source Language'))}</label>
                        <select id="trsDmsSourceLang" ${dms.loading ? 'disabled' : ''}>
                            ${renderLangOptions(SOURCE_LANG_OPTIONS, dms.sourceLang)}
                        </select>
                    </div>
                    <div class="trs-field">
                        <label for="trsDmsTargetLang">${esc(t('Ngôn ngữ đích', 'Target Language'))}</label>
                        <select id="trsDmsTargetLang" ${dms.loading ? 'disabled' : ''}>
                            ${renderLangOptions(TARGET_LANG_OPTIONS, dms.targetLang)}
                        </select>
                    </div>
                    <div class="trs-field trs-field-grow">
                        <label for="trsDmsTone">${esc(t('Văn phong', 'Tone Preset'))}</label>
                        <select id="trsDmsTone" ${dms.loading ? 'disabled' : ''}>
                            ${renderSelectOptions(TONE_OPTIONS, dms.tonePreset)}
                        </select>
                    </div>
                    <button type="button" class="btn btn-primary" id="trsDmsRunBtn" ${dms.loading || !dms.docKey ? 'disabled' : ''}>
                        <i class="fa-solid fa-book-open" aria-hidden="true"></i>
                        ${esc(dms.loading ? t('Đang dịch DMS...', 'Translating DMS Doc...') : t('Dịch tài liệu DMS', 'Translate DMS Doc'))}
                    </button>
                </div>

                <div class="trs-toggles">
                    <label class="trs-toggle-label">
                        <input type="checkbox" id="trsDmsUseGlossary" ${dms.useGlossary ? 'checked' : ''} ${dms.loading ? 'disabled' : ''}>
                        ${esc(t('Áp dụng Project Glossary', 'Apply Project Glossary'))}
                    </label>
                    <label class="trs-toggle-label">
                        <input type="checkbox" id="trsDmsBackgroundCheck" ${dms.background ? 'checked' : ''} ${dms.loading ? 'disabled' : ''}>
                        ${esc(t('Chạy nền (không khóa màn hình, có thể dừng)', 'Run in background (non-blocking, cancellable)'))}
                    </label>
                    <label class="trs-toggle-label" title="${esc(writeLocked ? t('Cần quyền doc:write để lưu tài liệu dịch vào DMS', 'Requires doc:write capability to save translated document') : '')}">
                        <input type="checkbox" id="trsDmsSaveAsDoc" ${dms.saveAsDoc && !writeLocked ? 'checked' : ''} ${dms.loading || writeLocked ? 'disabled' : ''}>
                        ${esc(t('Lưu thành tài liệu DMS liên kết (theo dõi staleness)', 'Save as Linked DMS Document (tracks staleness)'))}
                    </label>
                </div>

                ${dms.saveAsDoc && !writeLocked ? `
                    <div class="trs-form-grid">
                        <div class="trs-field">
                            <label for="trsDmsTargetDocKey">${esc(t('Doc Key mới (tùy chọn)', 'New Doc Key (optional)'))}</label>
                            <input type="text" id="trsDmsTargetDocKey" value="${esc(dms.targetDocKey)}" placeholder="${esc(suggestedKey || 'spec_vi')}">
                        </div>
                        <div class="trs-field">
                            <label for="trsDmsTargetTitle">${esc(t('Tiêu đề mới (tùy chọn)', 'New Title (optional)'))}</label>
                            <input type="text" id="trsDmsTargetTitle" value="${esc(dms.targetTitle)}" placeholder="${esc(t('Tự động thêm mã ngôn ngữ', 'Auto-appends language code'))}">
                        </div>
                        <div class="trs-field">
                            <label for="trsDmsTargetFolder">${esc(t('Thư mục DMS (tùy chọn)', 'Target Folder (optional)'))}</label>
                            <input type="text" id="trsDmsTargetFolder" value="${esc(dms.targetFolderPath)}" placeholder="/">
                        </div>
                    </div>
                ` : ''}
            </div>

            ${renderBgJobsBarContainer('trsDmsJobsBar', 'dms')}
            ${renderDeltaSavingsSummaryCard()}

            ${dms.docsError ? `
                <div class="trs-banner trs-banner-warn" role="status">
                    <div class="trs-banner-icon"><i class="fa-solid fa-triangle-exclamation" aria-hidden="true"></i></div>
                    <div class="trs-banner-body">${esc(dms.docsError)}</div>
                </div>
            ` : ''}

            ${dms.error ? `
                <div class="trs-banner trs-banner-danger" role="alert">
                    <div class="trs-banner-icon"><i class="fa-solid ${dms.errorStatus === 403 ? 'fa-shield-halved' : 'fa-circle-xmark'}" aria-hidden="true"></i></div>
                    <div class="trs-banner-body"><strong>${esc(dms.error)}</strong></div>
                </div>
            ` : ''}

            ${res ? `
                ${renderOfflineBannerHtml(res)}
                ${renderWarningsHtml(res.warnings)}

                ${res.saved_doc_key ? `
                    <div class="trs-banner trs-banner-ok" role="status">
                        <div class="trs-banner-icon"><i class="fa-solid fa-circle-check" aria-hidden="true"></i></div>
                        <div class="trs-banner-body">
                            <strong>${esc(t('Đã lưu tài liệu dịch vào Document Hub', 'Saved translated document to Document Hub'))}:</strong>
                            <code>${esc(res.saved_doc_key)}</code>
                            ${res.saved_doc_version ? `(${esc(res.saved_doc_version)})` : ''}
                            &middot; ${esc(t('Nguồn liên kết', 'Source ref'))}: <code>${esc(res.translation_source_ref || '')}</code>
                        </div>
                    </div>
                ` : ''}

                <div class="card trs-section-stack">
                    <div class="trs-pane-head">
                        <div class="trs-meta-strip">
                            <span class="trs-badge trs-badge-brand">${esc(res.source_doc_key || dms.docKey)}@${esc(res.source_doc_version || dms.version)}</span>
                            <span class="trs-badge">${esc(String(res.detected_source_lang || '?').toUpperCase())} &rarr; ${esc(String(res.target_lang || '').toUpperCase())}</span>
                            <span class="trs-badge">${esc(t('Đoạn', 'Chunks'))}: ${esc(String(res.chunk_count ?? 1))}</span>
                            ${renderGlossaryComplianceBadgeHtml(res)}
                            <span class="trs-badge ${isOfflineResult(res) ? 'trs-badge-warn' : 'trs-badge-ok'}">${esc(res.provider_used || 'local')}</span>
                        </div>
                        <div class="trs-actions-row">
                            <button type="button" class="btn btn-secondary btn-sm" id="trsDmsToggleViewBtn">
                                ${esc(dms.viewMode === 'rendered' ? t('Xem dạng Raw', 'View Raw') : t('Xem Markdown', 'View Rendered'))}
                            </button>
                            <button type="button" class="btn btn-secondary btn-sm" id="trsDmsCopyBtn">
                                <i class="fa-regular fa-copy" aria-hidden="true"></i>
                                ${esc(t('Sao chép', 'Copy'))}
                            </button>
                            ${res.job_id ? `
                                <button type="button" class="btn btn-primary btn-sm" id="trsDmsDownloadBtn" ${dms.downloading ? 'disabled' : ''}>
                                    <i class="fa-solid fa-download" aria-hidden="true"></i>
                                    ${esc(dms.downloading ? t('Đang tải...', 'Downloading...') : t('Tải .md', 'Download .md'))}
                                </button>
                            ` : ''}
                        </div>
                    </div>
                    ${renderGlossaryComplianceDetailsHtml(res)}
                    <div class="trs-output-box">${dmsOutputHtml || `<span class="trs-output-empty">${esc(t('(Trống)', '(Empty)'))}</span>`}</div>
                </div>
            ` : ''}
        </div>
    `;
}

function renderAutoExtractPanel(writeLocked) {
    const ae = state.glossary.autoExtract;
    if (!ae.open) return '';

    const pendingItems = ae.candidates.filter((c) => !c.added);
    const selectedCount = pendingItems.filter((c) => c.selected).length;
    const allSelected = pendingItems.length > 0 && selectedCount === pendingItems.length;

    return `
        <div class="trs-extract-card" id="trsGlAutoExtractPanel" role="region" aria-label="${esc(t('Đề xuất thuật ngữ từ DMS', 'Proposed Glossary Candidates'))}">
            <div class="trs-pane-head">
                <div>
                    <strong>
                        <i class="fa-solid fa-wand-magic-sparkles" aria-hidden="true"></i>
                        ${esc(t('Đề xuất thuật ngữ từ DMS (Proposed Glossary Candidates)', 'Proposed Glossary Candidates (Auto-Extracted from DMS)'))}
                    </strong>
                    <div class="trs-meta-strip" style="margin-top:0.35rem;">
                        <span class="trs-badge trs-badge-brand">${esc(t('Tài liệu đã quét', 'Docs Scanned'))}: ${esc(String(ae.docsScanned))}</span>
                        <span class="trs-badge">${esc(t('Đề xuất', 'Candidates'))}: ${esc(String(ae.candidates.length))}</span>
                        ${ae.existingSkipped > 0 ? `<span class="trs-badge">${esc(t('Đã có trong Glossary', 'Already in Glossary'))}: ${esc(String(ae.existingSkipped))}</span>` : ''}
                        ${ae.skippedUnauthorized > 0 ? `<span class="trs-badge trs-badge-warn">${esc(t('Bỏ qua do ACL', 'ACL Skipped'))}: ${esc(String(ae.skippedUnauthorized))}</span>` : ''}
                        ${ae.providerUsed ? `<span class="trs-badge trs-badge-info">${esc(ae.providerUsed)}${ae.modelUsed ? ` · ${esc(ae.modelUsed)}` : ''}</span>` : ''}
                    </div>
                </div>
                <div class="trs-actions-row">
                    ${!writeLocked && pendingItems.length > 0 ? `
                        <button type="button" class="btn btn-primary btn-sm" id="trsGlExtractApproveAllBtn" ${ae.approving || ae.loading || selectedCount === 0 ? 'disabled' : ''}>
                            <i class="fa-solid fa-check-double" aria-hidden="true"></i>
                            ${esc(ae.approving
                                ? t('Đang duyệt thêm...', 'Approving...')
                                : `${t('Duyệt thêm tất cả đã chọn', 'Approve All Selected')} (${selectedCount})`
                            )}
                        </button>
                    ` : ''}
                    <button type="button" class="btn btn-secondary btn-sm" id="trsGlExtractCloseBtn" ${ae.approving ? 'disabled' : ''}>
                        ${esc(t('Đóng', 'Close'))}
                    </button>
                </div>
            </div>

            ${ae.error ? `
                <div class="trs-banner trs-banner-danger" role="alert">
                    <div class="trs-banner-icon"><i class="fa-solid fa-circle-xmark" aria-hidden="true"></i></div>
                    <div class="trs-banner-body">${esc(ae.error)}</div>
                </div>
            ` : ''}

            ${renderWarningsHtml(ae.warnings)}

            ${ae.loading ? `
                <div class="trs-gl-hint">
                    <i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i>
                    <span>${esc(t('Đang quét tài liệu DMS để đề xuất thuật ngữ dự án...', 'Scanning authorized DMS documents for glossary candidates...'))}</span>
                </div>
            ` : ae.candidates.length > 0 ? `
                <div class="trs-table-wrap">
                    <table class="trs-table" id="trsGlExtractTable">
                        <thead>
                            <tr>
                                ${!writeLocked ? `
                                    <th style="width:32px;">
                                        <input type="checkbox" id="trsGlExtractSelectAll" ${allSelected ? 'checked' : ''} ${ae.approving ? 'disabled' : ''} aria-label="${esc(t('Chọn tất cả đề xuất', 'Select all candidates'))}">
                                    </th>
                                ` : ''}
                                <th>${esc(t('Thuật ngữ', 'Term'))}</th>
                                <th>${esc(t('Tần suất', 'Frequency'))}</th>
                                <th>${esc(t('Ngữ cảnh mẫu', 'Sample Context'))}</th>
                                <th>${esc(t('Thuật ngữ đích (có thể sửa)', 'Target Term (Editable)'))}</th>
                                <th>${esc(t('DNT', 'DNT'))}</th>
                                ${!writeLocked ? `<th>${esc(t('Thao tác', 'Action'))}</th>` : ''}
                            </tr>
                        </thead>
                        <tbody>
                            ${ae.candidates.map((cand, idx) => {
                                const rowBusy = ae.approving || ae.approvingIdx === idx;
                                return `
                                    <tr>
                                        ${!writeLocked ? `
                                            <td>
                                                <input type="checkbox" data-trs-extract-select="${esc(String(idx))}" ${cand.selected && !cand.added ? 'checked' : ''} ${cand.added || rowBusy ? 'disabled' : ''} aria-label="${esc(cand.term)}">
                                            </td>
                                        ` : ''}
                                        <td>
                                            <strong>${esc(cand.term)}</strong>
                                            ${cand.category ? `<div style="margin-top:0.2rem;"><span class="trs-badge">${esc(cand.category)}</span></div>` : ''}
                                        </td>
                                        <td>
                                            <span class="trs-badge">${esc(String(cand.frequency))}</span>
                                            ${cand.doc_count ? `<div style="font-size:0.72rem;color:var(--text-muted);margin-top:0.15rem;">${esc(String(cand.doc_count))} ${esc(t('tài liệu', 'docs'))}</div>` : ''}
                                        </td>
                                        <td>
                                            <div class="trs-extract-ctx">${esc(cand.sample_context || '—')}</div>
                                        </td>
                                        <td>
                                            <input type="text"
                                                class="trs-inline-input"
                                                data-trs-extract-target="${esc(String(idx))}"
                                                value="${esc(cand.target_term)}"
                                                placeholder="${esc(cand.do_not_translate ? t('Đã khóa không dịch (DNT)', 'Locked (DNT)') : t('Nhập bản dịch đích...', 'Enter target term...'))}"
                                                ${cand.do_not_translate || cand.added || writeLocked || rowBusy ? 'disabled' : ''}>
                                            ${cand.error ? `<div class="trs-row-err">${esc(cand.error)}</div>` : ''}
                                        </td>
                                        <td>
                                            <label class="trs-toggle-label">
                                                <input type="checkbox" data-trs-extract-dnt="${esc(String(idx))}" ${cand.do_not_translate ? 'checked' : ''} ${cand.added || writeLocked || rowBusy ? 'disabled' : ''}>
                                                <span>DNT</span>
                                            </label>
                                        </td>
                                        ${!writeLocked ? `
                                            <td>
                                                ${cand.added ? `
                                                    <span class="trs-badge trs-badge-ok">
                                                        <i class="fa-solid fa-check" aria-hidden="true"></i>
                                                        ${esc(t('Đã thêm', 'Added'))}
                                                    </span>
                                                ` : `
                                                    <button type="button" class="btn btn-primary btn-sm" data-trs-extract-approve="${esc(String(idx))}" ${rowBusy ? 'disabled' : ''}>
                                                        <i class="fa-solid fa-plus" aria-hidden="true"></i>
                                                        ${esc(ae.approvingIdx === idx ? t('Đang thêm...', 'Adding...') : t('Duyệt thêm', 'Approve'))}
                                                    </button>
                                                `}
                                            </td>
                                        ` : ''}
                                    </tr>
                                `;
                            }).join('')}
                        </tbody>
                    </table>
                </div>
            ` : !ae.error ? `
                <div class="trs-gl-hint">
                    <i class="fa-solid fa-circle-info" aria-hidden="true"></i>
                    <span>${esc(t('Không tìm thấy thuật ngữ mới nào từ các tài liệu DMS hiện có.', 'No new glossary candidates were found in the scanned DMS documents.'))}</span>
                </div>
            ` : ''}
        </div>
    `;
}

function renderGlossaryAndHistorySubTab() {
    const gl = state.glossary;
    const ae = gl.autoExtract;
    const h = state.history;
    const writeLocked = isWriteRestricted();

    const statusBadgeClass = (st, offline) => {
        const s = String(st || '').toLowerCase();
        if (s === 'failed') return 'trs-badge-danger';
        if (s === 'partial' || offline) return 'trs-badge-warn';
        if (s === 'completed') return 'trs-badge-ok';
        return 'trs-badge-info';
    };

    return `
        <div class="trs-section-stack">
            <div class="card trs-section-stack">
                <div class="trs-pane-head">
                    <div>
                        <h3 style="margin:0;font-size:1rem;">
                            <i class="fa-solid fa-book" aria-hidden="true"></i>
                            ${esc(t('Từ điển Thuật ngữ Dự án (Project Glossary)', 'Project Glossary'))}
                        </h3>
                        <p class="trs-header-sub">${esc(t('Quản lý thuật ngữ chuẩn và danh sách không dịch (Do Not Translate) theo dự án.', 'Manage project-specific terminology and Do Not Translate locks.'))}</p>
                    </div>
                    <div class="trs-actions-row">
                        ${!writeLocked ? `
                            <button type="button" class="btn btn-primary btn-sm" id="trsGlAddToggleBtn">
                                <i class="fa-solid fa-plus" aria-hidden="true"></i>
                                ${esc(gl.showForm && !gl.editingId ? t('Đóng biểu mẫu', 'Close Form') : t('Thêm thuật ngữ', 'Add Term'))}
                            </button>
                            <button type="button" class="btn btn-secondary btn-sm" id="trsGlImportBtn" ${gl.importing ? 'disabled' : ''}>
                                <i class="fa-solid fa-file-import" aria-hidden="true"></i>
                                ${esc(gl.importing ? t('Đang nhập...', 'Importing...') : t('Nhập Excel/CSV/JSON', 'Import XLSX/CSV/JSON'))}
                            </button>
                            <input type="file" id="trsGlImportInput" class="trs-hidden-input" accept=".xlsx,.csv,.json">
                            <label class="trs-compact-toggle" title="${esc(t('Tự động tạo đủ mọi chiều dịch khi nhập file đa cột (JA⇄VI, JA⇄EN, EN⇄VI)', 'Automatically generate all directions during multi-column import (JA⇄VI, JA⇄EN, EN⇄VI)'))}">
                                <input type="checkbox" id="trsGlImportBidirectional" ${gl.importBidirectional ? 'checked' : ''} ${gl.importing ? 'disabled' : ''}>
                                <span>${esc(t('Sinh đủ mọi chiều (JA⇄VI, JA⇄EN, EN⇄VI)', 'Generate all directions (JA⇄VI, JA⇄EN, EN⇄VI)'))}</span>
                            </label>
                        ` : ''}
                        <button type="button" class="btn btn-secondary btn-sm" id="trsGlAutoExtractBtn" ${ae.loading ? 'disabled' : ''}>
                            <i class="fa-solid fa-wand-magic-sparkles" aria-hidden="true"></i>
                            ${esc(ae.loading ? t('Đang quét DMS...', 'Scanning DMS...') : t('Quét đề xuất thuật ngữ từ DMS', 'Auto-Extract Terms from DMS'))}
                        </button>
                        <label class="trs-compact-toggle" title="${esc(t('Bật LLM để gợi ý bản dịch cho các thuật ngữ trích xuất (tự fallback ngoại tuyến nếu không có LLM)', 'Enable LLM to suggest translations for extracted terms (gracefully falls back offline if unavailable)'))}">
                            <input type="checkbox" id="trsGlAutoExtractLlmCheck" ${ae.useLlm ? 'checked' : ''} ${ae.loading ? 'disabled' : ''}>
                            <span>${esc(t('Dùng LLM gợi ý', 'Use LLM'))}</span>
                        </label>
                        <button type="button" class="btn btn-secondary btn-sm" id="trsGlSampleXlsxBtn" title="${esc(t('Tải tệp Excel mẫu đa cột JA/VI/EN', 'Download multilingual JA/VI/EN Excel template'))}">
                            <i class="fa-solid fa-file-excel" aria-hidden="true"></i>
                            ${esc(t('Tải mẫu Excel (JA/VI/EN)', 'Sample Excel (JA/VI/EN)'))}
                        </button>
                        <button type="button" class="btn btn-secondary btn-sm" id="trsGlSampleCsvBtn" title="${esc(t('Tải tệp CSV mẫu đa cột JA/VI/EN', 'Download multilingual JA/VI/EN CSV template'))}">
                            <i class="fa-solid fa-file-arrow-down" aria-hidden="true"></i>
                            ${esc(t('Tải mẫu CSV', 'Sample CSV'))}
                        </button>
                        <button type="button" class="btn btn-secondary btn-sm" id="trsGlExportCsvBtn">
                            <i class="fa-solid fa-file-csv" aria-hidden="true"></i> CSV
                        </button>
                        <button type="button" class="btn btn-secondary btn-sm" id="trsGlExportJsonBtn">
                            <i class="fa-solid fa-file-code" aria-hidden="true"></i> JSON
                        </button>
                    </div>
                </div>

                <div class="trs-gl-hint">
                    <i class="fa-solid fa-circle-info" aria-hidden="true"></i>
                    <span>${esc(t(
                        'Hỗ trợ upload trực tiếp file Excel .xlsx đa cột 日本語 (JA) | Tiếng Việt (VI) | English (EN), CSV hoặc JSON — hoặc tải file mẫu ở trên.',
                        'Supports direct upload of multi-column Excel .xlsx (日本語 (JA) | Tiếng Việt (VI) | English (EN)), CSV, or JSON — or download a sample template above.'
                    ))}</span>
                </div>

                ${renderAutoExtractPanel(writeLocked)}

                ${gl.showForm && !writeLocked ? `
                    <form id="trsGlTermForm" class="trs-section-stack" style="padding:0.85rem;border:1px solid var(--border-subtle);border-radius:var(--radius-sm, 6px);background:var(--bg-elevated);">
                        <div class="trs-pane-head">
                            <div class="trs-actions-row">
                                <strong>${esc(gl.editingId ? t('Chỉnh sửa thuật ngữ', 'Edit Glossary Term') : t('Thêm thuật ngữ mới', 'New Glossary Term'))}</strong>
                                ${!gl.editingId ? `
                                    <div class="trs-mode-switch" role="group" aria-label="${esc(t('Chế độ nhập thuật ngữ', 'Term entry mode'))}">
                                        <button type="button" id="trsGlModeSingleBtn" class="trs-mode-pill${!gl.quickMultiMode ? ' is-active' : ''}">
                                            ${esc(t('Cặp 1-1', '1-to-1 Pair'))}
                                        </button>
                                        <label class="trs-mode-pill${gl.quickMultiMode ? ' is-active' : ''}">
                                            <input type="checkbox" id="trsGlQuickMultiCheck" ${gl.quickMultiMode ? 'checked' : ''}>
                                            <span>${esc(t('Đa ngôn ngữ (JA / VI / EN)', 'Multi-Language (JA / VI / EN)'))}</span>
                                        </label>
                                    </div>
                                ` : ''}
                            </div>
                            <button type="button" class="btn btn-secondary btn-sm" id="trsGlFormCancelBtn">${esc(t('Hủy', 'Cancel'))}</button>
                        </div>
                        ${!gl.editingId && gl.quickMultiMode ? `
                            <div class="trs-form-grid">
                                <div class="trs-field">
                                    <label for="trsGlMultiJaTerm">${esc(gl.multiForm.do_not_translate ? t('Thuật ngữ khóa DNT', 'DNT Term') : t('Thuật ngữ Tiếng Nhật (JA)', 'Japanese Term (JA)'))}</label>
                                    <input type="text" id="trsGlMultiJaTerm" value="${esc(gl.multiForm.ja_term)}" placeholder="e.g. 基本設計書">
                                </div>
                                <div class="trs-field">
                                    <label for="trsGlMultiViTerm">${esc(t('Tiếng Việt (VI)', 'Vietnamese (VI)'))}</label>
                                    <input type="text" id="trsGlMultiViTerm" value="${esc(gl.multiForm.vi_term)}" ${gl.multiForm.do_not_translate ? 'disabled' : ''} placeholder="${esc(gl.multiForm.do_not_translate ? t('Đã khóa không dịch', 'Locked (DNT)') : 'e.g. Tài liệu thiết kế cơ bản')}">
                                </div>
                                <div class="trs-field">
                                    <label for="trsGlMultiEnTerm">${esc(t('Tiếng Anh (EN)', 'English (EN)'))}</label>
                                    <input type="text" id="trsGlMultiEnTerm" value="${esc(gl.multiForm.en_term)}" ${gl.multiForm.do_not_translate ? 'disabled' : ''} placeholder="${esc(gl.multiForm.do_not_translate ? t('Đã khóa không dịch', 'Locked (DNT)') : 'e.g. Basic Design Document')}">
                                </div>
                                <div class="trs-field">
                                    <label for="trsGlMultiDomainRole">${esc(t('Nhóm nghiệp vụ', 'Domain Role'))}</label>
                                    <select id="trsGlMultiDomainRole">
                                        ${renderSelectOptions(DOMAIN_ROLE_OPTIONS, gl.multiForm.domain_role)}
                                    </select>
                                </div>
                                <div class="trs-field trs-field-span-2">
                                    <label for="trsGlMultiContextNote">${esc(t('Ghi chú ngữ cảnh', 'Context Note'))}</label>
                                    <input type="text" id="trsGlMultiContextNote" value="${esc(gl.multiForm.context_note)}" placeholder="${esc(t('Ghi chú cho nhóm / LLM...', 'Usage note...'))}">
                                </div>
                            </div>
                            <div class="trs-pane-head">
                                <div class="trs-toggles">
                                    <label class="trs-toggle-label">
                                        <input type="checkbox" id="trsGlMultiDntCheck" ${gl.multiForm.do_not_translate ? 'checked' : ''}>
                                        <i class="fa-solid fa-lock" aria-hidden="true"></i>
                                        ${esc(t('Không dịch (DNT)', 'Do Not Translate (DNT)'))}
                                    </label>
                                    <label class="trs-toggle-label">
                                        <input type="checkbox" id="trsGlMultiBidirCheck" ${gl.multiForm.bidirectional && !gl.multiForm.do_not_translate ? 'checked' : ''} ${gl.multiForm.do_not_translate ? 'disabled' : ''}>
                                        ${esc(t('Sinh đủ mọi chiều (JA⇄VI, JA⇄EN, EN⇄VI)', 'Generate all directions (JA⇄VI, JA⇄EN, EN⇄VI)'))}
                                    </label>
                                    <label class="trs-toggle-label">
                                        <input type="checkbox" id="trsGlMultiCaseCheck" ${gl.multiForm.case_sensitive ? 'checked' : ''}>
                                        ${esc(t('Phân biệt hoa/thường', 'Case sensitive'))}
                                    </label>
                                </div>
                                <button type="submit" class="btn btn-primary btn-sm" id="trsGlSaveBtn" ${gl.saving ? 'disabled' : ''}>
                                    ${esc(gl.saving ? t('Đang lưu...', 'Saving...') : t('Lưu bộ thuật ngữ', 'Save Terms'))}
                                </button>
                            </div>
                        ` : `
                            <div class="trs-form-grid">
                                <div class="trs-field">
                                    <label for="trsGlSourceTerm">${esc(t('Thuật ngữ nguồn *', 'Source Term *'))}</label>
                                    <input type="text" id="trsGlSourceTerm" value="${esc(gl.form.source_term)}" required placeholder="e.g. Acceptance Criteria">
                                </div>
                                <div class="trs-field">
                                    <label for="trsGlTargetTerm">${esc(t('Thuật ngữ đích', 'Target Term'))}</label>
                                    <input type="text" id="trsGlTargetTerm" value="${esc(gl.form.target_term)}" ${gl.form.do_not_translate ? 'disabled' : ''} placeholder="${esc(gl.form.do_not_translate ? t('Đã khóa không dịch', 'Locked (Do Not Translate)') : 'e.g. Tiêu chí nghiệm thu')}">
                                </div>
                                <div class="trs-field">
                                    <label for="trsGlDomainRole">${esc(t('Ngữ cảnh', 'Domain Role'))}</label>
                                    <select id="trsGlDomainRole">
                                        ${renderSelectOptions(DOMAIN_ROLE_OPTIONS, gl.form.domain_role)}
                                    </select>
                                </div>
                                <div class="trs-field">
                                    <label for="trsGlSourceLang">${esc(t('Ngôn ngữ nguồn', 'Source Lang'))}</label>
                                    <select id="trsGlSourceLang">
                                        ${renderLangOptions(SOURCE_LANG_OPTIONS, gl.form.source_lang)}
                                    </select>
                                </div>
                                <div class="trs-field">
                                    <label for="trsGlTargetLang">${esc(t('Ngôn ngữ đích', 'Target Lang'))}</label>
                                    <select id="trsGlTargetLang">
                                        ${renderLangOptions(TARGET_LANG_OPTIONS, gl.form.target_lang)}
                                    </select>
                                </div>
                                <div class="trs-field">
                                    <label for="trsGlContextNote">${esc(t('Ghi chú ngữ cảnh', 'Context Note'))}</label>
                                    <input type="text" id="trsGlContextNote" value="${esc(gl.form.context_note)}" placeholder="${esc(t('Ghi chú cho nhóm / LLM...', 'Usage note...'))}">
                                </div>
                            </div>
                            <div class="trs-pane-head">
                                <div class="trs-toggles">
                                    <label class="trs-toggle-label">
                                        <input type="checkbox" id="trsGlDntCheck" ${gl.form.do_not_translate ? 'checked' : ''}>
                                        <i class="fa-solid fa-lock" aria-hidden="true"></i>
                                        ${esc(t('Không dịch (Do Not Translate)', 'Do Not Translate (Lock verbatim)'))}
                                    </label>
                                    <label class="trs-toggle-label">
                                        <input type="checkbox" id="trsGlCaseCheck" ${gl.form.case_sensitive ? 'checked' : ''}>
                                        ${esc(t('Phân biệt hoa/thường', 'Case sensitive'))}
                                    </label>
                                </div>
                                <button type="submit" class="btn btn-primary btn-sm" id="trsGlSaveBtn" ${gl.saving ? 'disabled' : ''}>
                                    ${esc(gl.saving ? t('Đang lưu...', 'Saving...') : (gl.editingId ? t('Cập nhật', 'Update Term') : t('Lưu thuật ngữ', 'Save Term')))}
                                </button>
                            </div>
                        `}
                    </form>
                ` : ''}

                <div class="trs-controls-bar">
                    <div class="trs-field trs-field-grow">
                        <label for="trsGlFilterQ">${esc(t('Tìm kiếm', 'Search'))}</label>
                        <input type="text" id="trsGlFilterQ" value="${esc(gl.filterQ)}" placeholder="${esc(t('Lọc theo thuật ngữ hoặc ghi chú...', 'Filter by term or note...'))}">
                    </div>
                    <div class="trs-field">
                        <label for="trsGlFilterTarget">${esc(t('Ngôn ngữ đích', 'Target Lang'))}</label>
                        <select id="trsGlFilterTarget">
                            <option value="">${esc(t('Tất cả', 'All'))}</option>
                            ${renderLangOptions(TARGET_LANG_OPTIONS, gl.filterTargetLang)}
                        </select>
                    </div>
                    <div class="trs-field">
                        <label for="trsGlFilterDomain">${esc(t('Ngữ cảnh', 'Domain'))}</label>
                        <select id="trsGlFilterDomain">
                            <option value="">${esc(t('Tất cả', 'All'))}</option>
                            ${renderSelectOptions(DOMAIN_ROLE_OPTIONS, gl.filterDomainRole)}
                        </select>
                    </div>
                    <button type="button" class="btn btn-secondary btn-sm" id="trsGlSearchBtn" ${gl.loading ? 'disabled' : ''}>
                        <i class="fa-solid fa-magnifying-glass" aria-hidden="true"></i>
                        ${esc(t('Lọc', 'Filter'))}
                    </button>
                </div>

                ${gl.error ? `
                    <div class="trs-banner trs-banner-danger" role="alert">
                        <div class="trs-banner-icon"><i class="fa-solid fa-circle-xmark" aria-hidden="true"></i></div>
                        <div class="trs-banner-body">${esc(gl.error)}</div>
                    </div>
                ` : ''}

                ${gl.importSummary ? `
                    <div class="trs-banner trs-banner-ok" role="status">
                        <div class="trs-banner-icon"><i class="fa-solid fa-file-circle-check" aria-hidden="true"></i></div>
                        <div class="trs-banner-body">
                            <strong>${esc(t('Kết quả nhập Glossary', 'Glossary Import Summary'))}:</strong>
                            +${esc(String(gl.importSummary.imported_count ?? 0))} ${esc(t('mới', 'added'))},
                            ${esc(String(gl.importSummary.updated_count ?? 0))} ${esc(t('cập nhật', 'updated'))},
                            ${esc(String(gl.importSummary.skipped_count ?? 0))} ${esc(t('bỏ qua', 'skipped'))}
                            ${Array.isArray(gl.importSummary.errors) && gl.importSummary.errors.length
                                ? `<p>${esc(gl.importSummary.errors.slice(0, 5).join(' | '))}</p>`
                                : ''}
                        </div>
                    </div>
                ` : ''}

                <div class="trs-table-wrap">
                    <table class="trs-table">
                        <thead>
                            <tr>
                                <th>${esc(t('Thuật ngữ nguồn', 'Source Term'))}</th>
                                <th>${esc(t('Thuật ngữ đích / Khóa DNT', 'Target Term / DNT Lock'))}</th>
                                <th>${esc(t('Cặp ngôn ngữ', 'Languages'))}</th>
                                <th>${esc(t('Ngữ cảnh', 'Domain'))}</th>
                                <th>${esc(t('Ghi chú', 'Note'))}</th>
                                ${!writeLocked ? `<th>${esc(t('Thao tác', 'Actions'))}</th>` : ''}
                            </tr>
                        </thead>
                        <tbody>
                            ${gl.loading ? `
                                <tr><td colspan="${writeLocked ? 5 : 6}">${esc(t('Đang tải glossary...', 'Loading glossary...'))}</td></tr>
                            ` : gl.terms.length ? gl.terms.map((term) => `
                                <tr>
                                    <td>
                                        <strong>${esc(term.source_term)}</strong>
                                        ${term.case_sensitive ? `<span class="trs-badge" title="${esc(t('Phân biệt hoa/thường', 'Case sensitive'))}">Aa</span>` : ''}
                                    </td>
                                    <td>
                                        ${term.do_not_translate
                                            ? `<span class="trs-badge trs-badge-dnt"><i class="fa-solid fa-lock" aria-hidden="true"></i> ${esc(t('Không dịch (DNT)', 'Do Not Translate'))}</span>`
                                            : esc(term.target_term)}
                                    </td>
                                    <td><span class="trs-badge">${esc(term.source_lang)} &rarr; ${esc(term.target_lang)}</span></td>
                                    <td>${esc(term.domain_role || 'general')}</td>
                                    <td>${esc(term.context_note || '—')}</td>
                                    ${!writeLocked ? `
                                        <td>
                                            <div class="trs-actions-row">
                                                <button type="button" class="btn btn-secondary btn-sm" data-trs-gl-edit="${esc(term.id)}" title="${esc(t('Sửa', 'Edit'))}">
                                                    <i class="fa-solid fa-pen" aria-hidden="true"></i>
                                                </button>
                                                <button type="button" class="btn btn-danger btn-sm" data-trs-gl-del="${esc(term.id)}" title="${esc(t('Xóa', 'Delete'))}">
                                                    <i class="fa-solid fa-trash" aria-hidden="true"></i>
                                                </button>
                                            </div>
                                        </td>
                                    ` : ''}
                                </tr>
                            `).join('') : `
                                <tr><td colspan="${writeLocked ? 5 : 6}">${esc(t('Chưa có thuật ngữ glossary nào cho dự án này.', 'No glossary terms defined for this project yet.'))}</td></tr>
                            `}
                        </tbody>
                    </table>
                </div>
            </div>

            <div class="card trs-section-stack">
                <div class="trs-pane-head">
                    <div>
                        <h3 style="margin:0;font-size:1rem;">
                            <i class="fa-solid fa-clock-rotate-left" aria-hidden="true"></i>
                            ${esc(t('Lịch sử Dịch thuật Gần đây', 'Recent Translation Jobs'))}
                        </h3>
                        <p class="trs-header-sub">${esc(t('Theo dõi trạng thái, nhà cung cấp AI và tải lại tệp đã dịch.', 'Inspect status, AI provider/offline mode, and re-download translated artifacts.'))}</p>
                    </div>
                    <div class="trs-actions-row">
                        <select id="trsHistTypeFilter" aria-label="${esc(t('Lọc theo loại', 'Filter by input type'))}">
                            <option value=""${h.filterInputType === '' ? ' selected' : ''}>${esc(t('Tất cả loại', 'All types'))}</option>
                            <option value="text"${h.filterInputType === 'text' ? ' selected' : ''}>Text</option>
                            <option value="file"${h.filterInputType === 'file' ? ' selected' : ''}>File</option>
                            <option value="batch"${h.filterInputType === 'batch' ? ' selected' : ''}>Batch ZIP</option>
                            <option value="dms_doc"${h.filterInputType === 'dms_doc' ? ' selected' : ''}>DMS Doc</option>
                            <option value="dms_delta"${h.filterInputType === 'dms_delta' ? ' selected' : ''}>DMS Delta</option>
                        </select>
                        <select id="trsHistLangFilter" aria-label="${esc(t('Lọc ngôn ngữ đích', 'Filter by target language'))}">
                            <option value="">${esc(t('Mọi ngôn ngữ', 'All languages'))}</option>
                            ${renderLangOptions(TARGET_LANG_OPTIONS, h.filterTargetLang)}
                        </select>
                        <button type="button" class="btn btn-secondary btn-sm" id="trsHistRefreshBtn" ${h.loading ? 'disabled' : ''}>
                            <i class="fa-solid fa-rotate-right" aria-hidden="true"></i>
                            ${esc(t('Làm mới', 'Refresh'))}
                        </button>
                    </div>
                </div>

                ${h.error ? `
                    <div class="trs-banner trs-banner-danger" role="alert">
                        <div class="trs-banner-icon"><i class="fa-solid fa-circle-xmark" aria-hidden="true"></i></div>
                        <div class="trs-banner-body">${esc(h.error)}</div>
                    </div>
                ` : ''}

                <div class="trs-table-wrap">
                    <table class="trs-table">
                        <thead>
                            <tr>
                                <th>${esc(t('Thời gian', 'Time'))}</th>
                                <th>${esc(t('Loại / Nguồn', 'Type / Source'))}</th>
                                <th>${esc(t('Ngôn ngữ', 'Languages'))}</th>
                                <th>${esc(t('Trạng thái', 'Status'))}</th>
                                <th>${esc(t('Đoạn', 'Chunks'))}</th>
                                <th>${esc(t('Nhà cung cấp', 'Provider'))}</th>
                                <th>${esc(t('Tải xuống', 'Download'))}</th>
                            </tr>
                        </thead>
                        <tbody>
                            ${h.loading ? `
                                <tr><td colspan="7">${esc(t('Đang tải lịch sử...', 'Loading job history...'))}</td></tr>
                            ` : h.jobs.length ? h.jobs.map((job) => {
                                const jid = String(job.id || job.job_id || '');
                                const srcLabel = job.source_filename || job.source_doc_key || t('Văn bản', 'Text snippet');
                                const langSrc = job.detected_source_lang || job.source_lang || 'auto';
                                const hasArtifact = Boolean(job.download_url || job.output_artifact_key);
                                const isExpanded = h.expandedJobId === jid;
                                const savedDk = String(job.saved_doc_key || '').trim();
                                const staleMatch = savedDk ? state.dms.staleDocMap.get(savedDk) : null;
                                const deltaBusy = Boolean(
                                    staleMatch
                                    && (state.dms.deltaRunningDocKey === savedDk || isDeltaBgRunningForDoc(savedDk))
                                );
                                return `
                                    <tr>
                                        <td>${esc(formatTimestamp(job.created_at))}</td>
                                        <td>
                                            <span class="trs-badge">${esc(job.input_type || 'text')}</span>
                                            <span style="margin-left:0.35rem;font-weight:600;">${esc(srcLabel)}</span>
                                            ${savedDk ? `
                                                <div style="font-size:0.74rem;color:var(--text-muted);display:flex;align-items:center;gap:0.35rem;flex-wrap:wrap;margin-top:0.2rem;">
                                                    <span>${esc(t('Đã lưu DMS', 'Saved DMS'))}: <code>${esc(savedDk)}</code></span>
                                                    ${staleMatch ? `
                                                        <span class="trs-badge trs-badge-warn" title="${esc(`${staleMatch.source_doc_key || ''}: ${staleMatch.source_old_version || '?'} -> ${staleMatch.source_latest_version || 'latest'}`)}">[Stale]</span>
                                                        ${!writeLocked ? `
                                                            <button type="button" class="btn btn-secondary btn-sm" data-trs-delta-doc="${esc(savedDk)}" ${deltaBusy ? 'disabled' : ''}>
                                                                <i class="fa-solid fa-bolt" aria-hidden="true"></i>
                                                                ${esc(deltaBusy ? t('Đang dịch...', 'Running...') : 'Delta')}
                                                            </button>
                                                        ` : ''}
                                                    ` : ''}
                                                </div>
                                            ` : ''}
                                        </td>
                                        <td><span class="trs-badge">${esc(String(langSrc).toUpperCase())} &rarr; ${esc(String(job.target_lang || '').toUpperCase())}</span></td>
                                        <td>
                                            <span class="trs-badge ${statusBadgeClass(job.status, job.is_partial_offline)}">
                                                ${esc(job.status || 'completed')}
                                                ${job.is_partial_offline ? ` · ${esc(t('offline', 'offline'))}` : ''}
                                            </span>
                                        </td>
                                        <td>${esc(String(job.chunk_count ?? 1))}</td>
                                        <td>
                                            <span>${esc(job.provider_used || 'local_offline_glossary')}</span>
                                            ${job.model_used ? `<div style="font-size:0.73rem;color:var(--text-muted);">${esc(job.model_used)}</div>` : ''}
                                        </td>
                                        <td>
                                            <div class="trs-actions-row">
                                                ${hasArtifact ? `
                                                    <button type="button" class="btn btn-primary btn-sm" data-trs-job-dl="${esc(jid)}" data-trs-job-name="${esc(job.source_filename || `job_${jid}.${job.output_format || 'md'}`)}" ${h.downloadingJobId === jid ? 'disabled' : ''}>
                                                        <i class="fa-solid fa-download" aria-hidden="true"></i>
                                                        ${esc(t('Tải', 'Download'))}
                                                    </button>
                                                ` : `<span style="font-size:0.75rem;color:var(--text-muted);">—</span>`}
                                                <button type="button" class="btn btn-secondary btn-sm" data-trs-job-preview="${esc(jid)}">
                                                    ${esc(isExpanded ? t('Ẩn', 'Hide') : t('Xem', 'Preview'))}
                                                </button>
                                            </div>
                                        </td>
                                    </tr>
                                    ${isExpanded ? `
                                        <tr>
                                            <td colspan="7">
                                                <div class="trs-split-grid">
                                                    <div class="trs-pane">
                                                        <span class="trs-pane-title">${esc(t('Bản gốc (xem trước)', 'Source Preview'))}</span>
                                                        <div class="trs-preview-box">${esc(job.source_preview || '—')}</div>
                                                    </div>
                                                    <div class="trs-pane">
                                                        <span class="trs-pane-title">${esc(t('Bản dịch (xem trước)', 'Translated Preview'))}</span>
                                                        <div class="trs-preview-box">${esc(job.translated_preview || '—')}</div>
                                                    </div>
                                                </div>
                                            </td>
                                        </tr>
                                    ` : ''}
                                `;
                            }).join('') : `
                                <tr><td colspan="7">${esc(t('Chưa có lịch sử dịch thuật nào.', 'No translation jobs recorded yet.'))}</td></tr>
                            `}
                        </tbody>
                    </table>
                </div>
            </div>
        </div>
    `;
}

function render() {
    const host = getHost();
    if (!host) return;
    injectStyles();

    const subTabs = [
        { key: 'text', icon: 'fa-align-left', vi: 'Dịch Văn bản (Stream)', en: 'Text Translation (SSE)' },
        { key: 'file', icon: 'fa-file-lines', vi: 'Dịch Tệp (Giữ định dạng)', en: 'File Translation' },
        { key: 'dms', icon: 'fa-folder-open', vi: 'Dịch Tài liệu DMS', en: 'DMS Document' },
        { key: 'glossary', icon: 'fa-book-bookmark', vi: 'Glossary & Lịch sử', en: 'Glossary & History' }
    ];

    let bodyHtml = '';
    if (state.activeSubTab === 'text') bodyHtml = renderTextSubTab();
    else if (state.activeSubTab === 'file') bodyHtml = renderFileSubTab();
    else if (state.activeSubTab === 'dms') bodyHtml = renderDmsSubTab();
    else bodyHtml = renderGlossaryAndHistorySubTab();

    host.innerHTML = `
        <div class="trs-shell">
            <div class="trs-header">
                <div>
                    <h2 class="trs-header-title">
                        <i class="fa-solid fa-language" aria-hidden="true"></i>
                        ${esc(t('Phòng Dịch thuật (Translation Studio)', 'Translation Studio'))}
                    </h2>
                    <p class="trs-header-sub">
                        ${esc(t('Dịch văn bản trực tiếp (SSE), tệp Office/Markdown giữ nguyên định dạng, tài liệu DMS có kiểm soát ACL và Project Glossary.', 'Air-gapped SSE text streaming, format-preserving Office/Markdown files, ACL-checked DMS documents, and project glossaries.'))}
                    </p>
                </div>
                <div class="trs-header-meta">
                    <span class="trs-badge trs-badge-brand">${esc(t('Dự án', 'Project'))}: ${esc(state.projectId)}</span>
                    <span class="trs-badge">${esc(t('Nhánh', 'Branch'))}: ${esc(state.branch)}</span>
                </div>
            </div>

            <nav class="trs-subnav" role="tablist" aria-label="${esc(t('Chế độ dịch thuật', 'Translation modes'))}">
                ${subTabs.map((tab) => `
                    <button type="button"
                        role="tab"
                        aria-selected="${state.activeSubTab === tab.key ? 'true' : 'false'}"
                        class="trs-subnav-btn${state.activeSubTab === tab.key ? ' active' : ''}"
                        data-trs-subtab="${esc(tab.key)}">
                        <i class="fa-solid ${esc(tab.icon)}" aria-hidden="true"></i>
                        ${esc(t(tab.vi, tab.en))}
                        ${tab.key === 'file' && hasInFlightBgJobsForScope('file') ? `<span class="trs-badge trs-badge-brand">${esc(t('Đang chạy', 'Running'))}</span>` : ''}
                        ${tab.key === 'dms' && hasInFlightBgJobsForScope('dms') ? `<span class="trs-badge trs-badge-brand">${esc(t('Đang chạy', 'Running'))}</span>` : ''}
                        ${tab.key === 'dms' && state.dms.staleDocs.length ? `<span class="trs-badge trs-badge-warn">${esc(String(state.dms.staleDocs.length))} ${esc(t('cũ', 'stale'))}</span>` : ''}
                        ${tab.key === 'glossary' && state.glossary.terms.length ? `<span class="trs-badge">${esc(String(state.glossary.terms.length))}</span>` : ''}
                    </button>
                `).join('')}
            </nav>

            ${bodyHtml}
        </div>
    `;

    bindEvents(host);
}

// =========================================================================
// Event Binding (Strictly addEventListener — Zero Inline on*=)
// =========================================================================

function bindEvents(host) {
    // Sub-tab navigation
    host.querySelectorAll('[data-trs-subtab]').forEach((btn) => {
        btn.addEventListener('click', () => {
            const key = btn.getAttribute('data-trs-subtab');
            if (key) switchSubTab(key);
        });
    });

    if (state.activeSubTab === 'text') bindTextEvents(host);
    else if (state.activeSubTab === 'file') bindFileEvents(host);
    else if (state.activeSubTab === 'dms') bindDmsEvents(host);
    else if (state.activeSubTab === 'glossary') bindGlossaryAndHistoryEvents(host);
}

function bindTextEvents(host) {
    const tx = state.text;

    host.querySelector('#trsTextSourceLang')?.addEventListener('change', (e) => {
        tx.sourceLang = e.target.value;
    });
    host.querySelector('#trsTextTargetLang')?.addEventListener('change', (e) => {
        tx.targetLang = e.target.value;
    });
    host.querySelector('#trsTextSwapLangBtn')?.addEventListener('click', () => {
        const prevSrc = tx.sourceLang;
        const prevTgt = tx.targetLang;
        if (prevSrc && prevSrc !== 'auto') {
            tx.sourceLang = prevTgt;
            tx.targetLang = prevSrc;
        } else {
            tx.sourceLang = prevTgt;
            tx.targetLang = prevTgt === 'en' ? 'vi' : 'en';
        }
        render();
    });
    host.querySelector('#trsTextTone')?.addEventListener('change', (e) => {
        tx.tonePreset = e.target.value;
    });
    host.querySelector('#trsTextUseGlossary')?.addEventListener('change', (e) => {
        tx.useGlossary = Boolean(e.target.checked);
    });
    host.querySelector('#trsTextPreserveMd')?.addEventListener('change', (e) => {
        tx.preserveMarkdown = Boolean(e.target.checked);
        updateStreamingOutputDom();
    });
    host.querySelector('#trsTextSaveJob')?.addEventListener('change', (e) => {
        tx.saveJob = Boolean(e.target.checked);
    });

    const textarea = host.querySelector('#trsTextSourceInput');
    if (textarea) {
        textarea.addEventListener('input', (e) => {
            tx.sourceText = e.target.value;
            const counter = host.querySelector('#trsTextCharCounter');
            if (counter) {
                const len = tx.sourceText.length;
                counter.textContent = `${len.toLocaleString()} / ${MAX_TEXT_CHARS.toLocaleString()}`;
                counter.classList.toggle('is-over', len > MAX_TEXT_CHARS);
            }
            const clearBtn = host.querySelector('#trsTextClearBtn');
            if (clearBtn) clearBtn.disabled = tx.streaming || !tx.sourceText;
            const runBtn = host.querySelector('#trsTextRunBtn');
            if (runBtn) runBtn.disabled = tx.streaming || tx.sourceText.length > MAX_TEXT_CHARS;
        });
        textarea.addEventListener('keydown', (e) => {
            if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
                e.preventDefault();
                translateText();
            }
        });
    }

    host.querySelector('#trsTextRunBtn')?.addEventListener('click', () => translateText());
    host.querySelector('#trsTextCancelBtn')?.addEventListener('click', () => cancelTextStream());
    host.querySelector('#trsTextClearBtn')?.addEventListener('click', () => {
        tx.sourceText = '';
        tx.translatedText = '';
        tx.error = '';
        tx.meta = null;
        tx.result = null;
        tx.stoppedByUser = false;
        render();
    });
    host.querySelector('#trsTextToggleViewBtn')?.addEventListener('click', () => {
        tx.viewMode = tx.viewMode === 'rendered' ? 'raw' : 'rendered';
        render();
    });
    host.querySelector('#trsTextCopyBtn')?.addEventListener('click', () => {
        copyTextToClipboard(tx.translatedText);
    });
    host.querySelector('#trsTextDownloadBtn')?.addEventListener('click', () => {
        if (!tx.translatedText) return;
        const ext = tx.preserveMarkdown ? 'md' : 'txt';
        const blob = new Blob([tx.translatedText], { type: 'text/plain;charset=utf-8' });
        triggerBlobDownload(blob, `translation_${state.projectId}_${tx.targetLang}.${ext}`);
    });
}

function bindFileEvents(host) {
    const f = state.file;
    const dropzone = host.querySelector('#trsFileDropzone');
    const fileInput = host.querySelector('#trsFileInput');

    if (dropzone && fileInput) {
        dropzone.addEventListener('click', () => {
            if (!f.loading) fileInput.click();
        });
        dropzone.addEventListener('keydown', (e) => {
            if ((e.key === 'Enter' || e.key === ' ') && !f.loading) {
                e.preventDefault();
                fileInput.click();
            }
        });
        dropzone.addEventListener('dragover', (e) => {
            e.preventDefault();
            dropzone.classList.add('is-dragover');
        });
        dropzone.addEventListener('dragleave', () => {
            dropzone.classList.remove('is-dragover');
        });
        dropzone.addEventListener('drop', (e) => {
            e.preventDefault();
            dropzone.classList.remove('is-dragover');
            const dropped = e.dataTransfer?.files;
            if (dropped && dropped.length) {
                setSelectedUploadFiles(dropped, { append: f.selectedFiles.length > 0 });
            }
        });
        fileInput.addEventListener('change', (e) => {
            const picked = e.target.files;
            if (picked && picked.length) {
                setSelectedUploadFiles(picked, { append: f.selectedFiles.length > 0 });
            }
            e.target.value = '';
        });
    }

    host.querySelector('#trsFileClearAllBtn')?.addEventListener('click', () => clearSelectedUploadFiles());
    host.querySelectorAll('[data-trs-file-remove]').forEach((btn) => {
        btn.addEventListener('click', () => {
            const idx = Number(btn.getAttribute('data-trs-file-remove'));
            if (Number.isInteger(idx)) removeSelectedUploadFile(idx);
        });
    });

    host.querySelector('#trsFileSourceLang')?.addEventListener('change', (e) => {
        f.sourceLang = e.target.value;
    });
    host.querySelector('#trsFileTargetLang')?.addEventListener('change', (e) => {
        f.targetLang = e.target.value;
    });
    host.querySelector('#trsFileOutputMode')?.addEventListener('change', (e) => {
        f.outputMode = e.target.value;
    });
    host.querySelector('#trsFileTone')?.addEventListener('change', (e) => {
        f.tonePreset = e.target.value;
    });
    host.querySelector('#trsFileUseGlossary')?.addEventListener('change', (e) => {
        f.useGlossary = Boolean(e.target.checked);
    });
    host.querySelector('#trsFileTranslateHeaders')?.addEventListener('change', (e) => {
        f.translateHeaders = Boolean(e.target.checked);
    });
    host.querySelector('#trsFileBackgroundCheck')?.addEventListener('change', (e) => {
        f.background = Boolean(e.target.checked);
    });
    host.querySelector('#trsFileSaveJob')?.addEventListener('change', (e) => {
        f.saveJob = Boolean(e.target.checked);
    });
    host.querySelector('#trsFileRunBtn')?.addEventListener('click', () => runFileTranslation());
    bindBgJobsBarEvents(host.querySelector('#trsFileJobsBar'));

    host.querySelector('#trsFileDownloadBtn')?.addEventListener('click', async () => {
        if (!f.result?.job_id || f.downloading) return;
        f.downloading = true;
        render();
        try {
            await downloadJobArtifact(f.result.job_id, f.result.output_filename);
        } finally {
            f.downloading = false;
            render();
        }
    });
}

function bindDmsEvents(host) {
    const dms = state.dms;

    host.querySelector('#trsDmsDocFilter')?.addEventListener('input', (e) => {
        dms.docFilter = e.target.value;
        const select = host.querySelector('#trsDmsDocSelect');
        if (select) {
            const needle = dms.docFilter.trim().toLowerCase();
            const list = needle
                ? dms.docs.filter((d) => (
                    String(d.doc_key || '').toLowerCase().includes(needle)
                    || String(d.title || '').toLowerCase().includes(needle)
                ))
                : dms.docs;
            select.innerHTML = list.length
                ? list.map((d) => {
                    const dk = String(d.doc_key || '');
                    const label = formatDmsDocOptionLabel(d);
                    return `<option value="${esc(dk)}"${dk === dms.docKey ? ' selected' : ''}>${esc(label)}</option>`;
                }).join('')
                : `<option value="">${esc(t('Không tìm thấy tài liệu khớp', 'No matching documents'))}</option>`;
        }
    });
    host.querySelector('#trsDmsDocSelect')?.addEventListener('change', (e) => {
        dms.docKey = e.target.value;
        dms.version = 'latest';
        loadDmsDocVersions(dms.docKey);
    });
    host.querySelector('#trsDmsVersionSelect')?.addEventListener('change', (e) => {
        dms.version = e.target.value;
    });
    host.querySelector('#trsDmsReloadDocsBtn')?.addEventListener('click', () => loadDmsDocuments());
    host.querySelector('#trsDmsSourceLang')?.addEventListener('change', (e) => {
        dms.sourceLang = e.target.value;
    });
    host.querySelector('#trsDmsTargetLang')?.addEventListener('change', (e) => {
        dms.targetLang = e.target.value;
        if (dms.saveAsDoc) render();
    });
    host.querySelector('#trsDmsTone')?.addEventListener('change', (e) => {
        dms.tonePreset = e.target.value;
    });
    host.querySelector('#trsDmsUseGlossary')?.addEventListener('change', (e) => {
        dms.useGlossary = Boolean(e.target.checked);
    });
    host.querySelector('#trsDmsBackgroundCheck')?.addEventListener('change', (e) => {
        dms.background = Boolean(e.target.checked);
    });
    host.querySelector('#trsDmsSaveAsDoc')?.addEventListener('change', (e) => {
        dms.saveAsDoc = Boolean(e.target.checked);
        render();
    });
    host.querySelector('#trsDmsTargetDocKey')?.addEventListener('input', (e) => {
        dms.targetDocKey = e.target.value;
    });
    host.querySelector('#trsDmsTargetTitle')?.addEventListener('input', (e) => {
        dms.targetTitle = e.target.value;
    });
    host.querySelector('#trsDmsTargetFolder')?.addEventListener('input', (e) => {
        dms.targetFolderPath = e.target.value;
    });
    host.querySelector('#trsDmsRunBtn')?.addEventListener('click', () => runDmsTranslation());
    bindBgJobsBarEvents(host.querySelector('#trsDmsJobsBar'));
    host.querySelectorAll('[data-trs-delta-doc]').forEach((btn) => {
        btn.addEventListener('click', () => {
            const dk = btn.getAttribute('data-trs-delta-doc');
            if (dk) runDmsDeltaRetranslate(dk, { switchToDms: false });
        });
    });
    host.querySelector('#trsDmsDeltaSummaryCloseBtn')?.addEventListener('click', () => {
        dms.deltaResult = null;
        render();
    });
    host.querySelector('#trsDmsToggleViewBtn')?.addEventListener('click', () => {
        dms.viewMode = dms.viewMode === 'rendered' ? 'raw' : 'rendered';
        render();
    });
    host.querySelector('#trsDmsCopyBtn')?.addEventListener('click', () => {
        copyTextToClipboard(dms.result?.translated_markdown || '');
    });
    host.querySelector('#trsDmsDownloadBtn')?.addEventListener('click', async () => {
        if (!dms.result?.job_id || dms.downloading) return;
        dms.downloading = true;
        render();
        try {
            const fname = `${dms.result.source_doc_key || dms.docKey || 'dms'}_${dms.result.target_lang || dms.targetLang}.md`;
            await downloadJobArtifact(dms.result.job_id, fname);
        } finally {
            dms.downloading = false;
            render();
        }
    });
}

function bindGlossaryAndHistoryEvents(host) {
    const gl = state.glossary;
    const h = state.history;

    host.querySelector('#trsGlAddToggleBtn')?.addEventListener('click', () => {
        if (gl.showForm && !gl.editingId) {
            gl.showForm = false;
        } else {
            resetGlossaryForm();
            gl.showForm = true;
        }
        render();
    });

    const importBtn = host.querySelector('#trsGlImportBtn');
    const importInput = host.querySelector('#trsGlImportInput');
    if (importBtn && importInput) {
        importBtn.addEventListener('click', () => importInput.click());
        importInput.addEventListener('change', (e) => {
            const picked = e.target.files?.[0];
            e.target.value = '';
            if (picked) importGlossaryFile(picked);
        });
    }

    host.querySelector('#trsGlImportBidirectional')?.addEventListener('change', (e) => {
        gl.importBidirectional = Boolean(e.target.checked);
    });
    host.querySelector('#trsGlAutoExtractBtn')?.addEventListener('click', () => runGlossaryAutoExtract());
    host.querySelector('#trsGlAutoExtractLlmCheck')?.addEventListener('change', (e) => {
        gl.autoExtract.useLlm = Boolean(e.target.checked);
    });
    host.querySelector('#trsGlExtractCloseBtn')?.addEventListener('click', () => {
        gl.autoExtract.open = false;
        render();
    });
    host.querySelector('#trsGlExtractApproveAllBtn')?.addEventListener('click', () => approveSelectedExtractedCandidates());
    host.querySelector('#trsGlExtractSelectAll')?.addEventListener('change', (e) => {
        const checked = Boolean(e.target.checked);
        gl.autoExtract.candidates.forEach((cand) => {
            if (!cand.added) cand.selected = checked;
        });
        render();
    });
    const syncExtractApproveAllButton = () => {
        const btn = host.querySelector('#trsGlExtractApproveAllBtn');
        if (!btn) return;
        const pending = gl.autoExtract.candidates.filter((c) => !c.added);
        const selCount = pending.filter((c) => c.selected).length;
        btn.disabled = gl.autoExtract.approving || gl.autoExtract.loading || selCount === 0;
        btn.innerHTML = `<i class="fa-solid fa-check-double" aria-hidden="true"></i> ${esc(`${t('Duyệt thêm tất cả đã chọn', 'Approve All Selected')} (${selCount})`)}`;
        const selAll = host.querySelector('#trsGlExtractSelectAll');
        if (selAll) selAll.checked = pending.length > 0 && selCount === pending.length;
    };
    host.querySelectorAll('[data-trs-extract-select]').forEach((chk) => {
        chk.addEventListener('change', (e) => {
            const idx = Number(chk.getAttribute('data-trs-extract-select'));
            const item = gl.autoExtract.candidates[idx];
            if (item && !item.added) {
                item.selected = Boolean(e.target.checked);
                syncExtractApproveAllButton();
            }
        });
    });
    host.querySelectorAll('[data-trs-extract-target]').forEach((inp) => {
        inp.addEventListener('input', (e) => {
            const idx = Number(inp.getAttribute('data-trs-extract-target'));
            const item = gl.autoExtract.candidates[idx];
            if (!item) return;
            item.target_term = e.target.value;
            item.error = '';
            if (item.target_term.trim() && !item.selected && !item.added) {
                item.selected = true;
                const rowChk = host.querySelector(`[data-trs-extract-select="${idx}"]`);
                if (rowChk) rowChk.checked = true;
                syncExtractApproveAllButton();
            }
        });
    });
    host.querySelectorAll('[data-trs-extract-dnt]').forEach((chk) => {
        chk.addEventListener('change', (e) => {
            const idx = Number(chk.getAttribute('data-trs-extract-dnt'));
            const item = gl.autoExtract.candidates[idx];
            if (!item || item.added) return;
            item.do_not_translate = Boolean(e.target.checked);
            item.error = '';
            if (item.do_not_translate) item.selected = true;
            render();
        });
    });
    host.querySelectorAll('[data-trs-extract-approve]').forEach((btn) => {
        btn.addEventListener('click', () => {
            const idx = Number(btn.getAttribute('data-trs-extract-approve'));
            if (Number.isInteger(idx)) approveSingleExtractedCandidate(idx);
        });
    });
    host.querySelector('#trsGlSampleXlsxBtn')?.addEventListener('click', () => downloadGlossarySample('xlsx'));
    host.querySelector('#trsGlSampleCsvBtn')?.addEventListener('click', () => downloadGlossarySample('csv'));
    host.querySelector('#trsGlExportCsvBtn')?.addEventListener('click', () => exportGlossary('csv'));
    host.querySelector('#trsGlExportJsonBtn')?.addEventListener('click', () => exportGlossary('json'));

    host.querySelector('#trsGlModeSingleBtn')?.addEventListener('click', () => {
        if (gl.quickMultiMode) {
            gl.quickMultiMode = false;
            gl.error = '';
            render();
        }
    });
    host.querySelector('#trsGlQuickMultiCheck')?.addEventListener('change', (e) => {
        gl.quickMultiMode = Boolean(e.target.checked);
        gl.error = '';
        render();
    });

    host.querySelector('#trsGlMultiJaTerm')?.addEventListener('input', (e) => {
        gl.multiForm.ja_term = e.target.value;
    });
    host.querySelector('#trsGlMultiViTerm')?.addEventListener('input', (e) => {
        gl.multiForm.vi_term = e.target.value;
    });
    host.querySelector('#trsGlMultiEnTerm')?.addEventListener('input', (e) => {
        gl.multiForm.en_term = e.target.value;
    });
    host.querySelector('#trsGlMultiDomainRole')?.addEventListener('change', (e) => {
        gl.multiForm.domain_role = e.target.value;
    });
    host.querySelector('#trsGlMultiContextNote')?.addEventListener('input', (e) => {
        gl.multiForm.context_note = e.target.value;
    });
    host.querySelector('#trsGlMultiDntCheck')?.addEventListener('change', (e) => {
        gl.multiForm.do_not_translate = Boolean(e.target.checked);
        render();
    });
    host.querySelector('#trsGlMultiBidirCheck')?.addEventListener('change', (e) => {
        gl.multiForm.bidirectional = Boolean(e.target.checked);
    });
    host.querySelector('#trsGlMultiCaseCheck')?.addEventListener('change', (e) => {
        gl.multiForm.case_sensitive = Boolean(e.target.checked);
    });

    host.querySelector('#trsGlFormCancelBtn')?.addEventListener('click', () => {
        resetGlossaryForm();
        gl.showForm = false;
        render();
    });
    host.querySelector('#trsGlSourceTerm')?.addEventListener('input', (e) => {
        gl.form.source_term = e.target.value;
    });
    host.querySelector('#trsGlTargetTerm')?.addEventListener('input', (e) => {
        gl.form.target_term = e.target.value;
    });
    host.querySelector('#trsGlDomainRole')?.addEventListener('change', (e) => {
        gl.form.domain_role = e.target.value;
    });
    host.querySelector('#trsGlSourceLang')?.addEventListener('change', (e) => {
        gl.form.source_lang = e.target.value;
    });
    host.querySelector('#trsGlTargetLang')?.addEventListener('change', (e) => {
        gl.form.target_lang = e.target.value;
    });
    host.querySelector('#trsGlContextNote')?.addEventListener('input', (e) => {
        gl.form.context_note = e.target.value;
    });
    host.querySelector('#trsGlDntCheck')?.addEventListener('change', (e) => {
        gl.form.do_not_translate = Boolean(e.target.checked);
        render();
    });
    host.querySelector('#trsGlCaseCheck')?.addEventListener('change', (e) => {
        gl.form.case_sensitive = Boolean(e.target.checked);
    });
    host.querySelector('#trsGlTermForm')?.addEventListener('submit', (e) => {
        e.preventDefault();
        saveGlossaryTerm();
    });

    host.querySelector('#trsGlFilterQ')?.addEventListener('input', (e) => {
        gl.filterQ = e.target.value;
    });
    host.querySelector('#trsGlFilterQ')?.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') {
            e.preventDefault();
            loadGlossary();
        }
    });
    host.querySelector('#trsGlFilterTarget')?.addEventListener('change', (e) => {
        gl.filterTargetLang = e.target.value;
        loadGlossary();
    });
    host.querySelector('#trsGlFilterDomain')?.addEventListener('change', (e) => {
        gl.filterDomainRole = e.target.value;
        loadGlossary();
    });
    host.querySelector('#trsGlSearchBtn')?.addEventListener('click', () => loadGlossary());

    host.querySelectorAll('[data-trs-gl-edit]').forEach((btn) => {
        btn.addEventListener('click', () => {
            const id = btn.getAttribute('data-trs-gl-edit');
            if (id) openGlossaryEdit(id);
        });
    });
    host.querySelectorAll('[data-trs-gl-del]').forEach((btn) => {
        btn.addEventListener('click', () => {
            const id = btn.getAttribute('data-trs-gl-del');
            if (id) deleteGlossaryTerm(id);
        });
    });

    host.querySelector('#trsHistTypeFilter')?.addEventListener('change', (e) => {
        h.filterInputType = e.target.value;
        refreshHistory();
    });
    host.querySelector('#trsHistLangFilter')?.addEventListener('change', (e) => {
        h.filterTargetLang = e.target.value;
        refreshHistory();
    });
    host.querySelector('#trsHistRefreshBtn')?.addEventListener('click', () => refreshHistory());

    host.querySelectorAll('[data-trs-job-dl]').forEach((btn) => {
        btn.addEventListener('click', async () => {
            const jobId = btn.getAttribute('data-trs-job-dl');
            const name = btn.getAttribute('data-trs-job-name') || undefined;
            if (!jobId || h.downloadingJobId) return;
            h.downloadingJobId = jobId;
            render();
            try {
                await downloadJobArtifact(jobId, name);
            } finally {
                h.downloadingJobId = null;
                render();
            }
        });
    });
    host.querySelectorAll('[data-trs-job-preview]').forEach((btn) => {
        btn.addEventListener('click', () => {
            const jobId = btn.getAttribute('data-trs-job-preview');
            h.expandedJobId = h.expandedJobId === jobId ? null : jobId;
            render();
        });
    });
    host.querySelectorAll('[data-trs-delta-doc]').forEach((btn) => {
        btn.addEventListener('click', () => {
            const dk = btn.getAttribute('data-trs-delta-doc');
            if (dk) runDmsDeltaRetranslate(dk, { switchToDms: true });
        });
    });
}

// =========================================================================
// Public Lifecycle & Tab Switching API
// =========================================================================

function resetProjectScopedState() {
    stopBgJobPolling();
    state.activeBgJobs = [];
    state.dismissedBgJobIds.clear();
    state.dms.docs = [];
    state.dms.staleDocs = [];
    state.dms.staleDocMap = new Map();
    state.dms.versions = [];
    state.dms.docKey = '';
    state.dms.deltaRunningDocKey = '';
    state.dms.deltaResult = null;
    state.dms.result = null;
    state.glossary.terms = [];
    state.glossary.importSummary = null;
    resetAutoExtractState();
    state.history.jobs = [];
}

export async function switchSubTab(subTabKey) {
    const key = String(subTabKey || '').trim().toLowerCase();
    if (!VALID_SUB_TABS.has(key)) return;
    state.activeSubTab = key;
    render();

    if (key === 'dms' && !state.dms.docs.length && !state.dms.docsLoading) {
        await loadDmsDocuments();
    } else if (key === 'glossary') {
        await Promise.all([loadGlossary(), refreshHistory(), loadStaleDmsDocs({ skipRender: true })]);
        if (isTabActive()) render();
    }
}

export async function onActivate(payload = {}) {
    bindLifecycleCleanup();
    if (payload && payload.container) {
        hostContainer = payload.container;
    } else if (!hostContainer && typeof document !== 'undefined') {
        hostContainer = document.getElementById(HOST_ID);
    }

    const ctx = payload?.context || (PBWorkbench && typeof PBWorkbench.getContext === 'function' ? PBWorkbench.getContext() : {});
    const nextProj = ctx?.projectId || 'default';
    const nextSrc = ctx?.sourceId || '';
    const nextBr = ctx?.branch === '%' ? 'main' : (ctx?.branch || 'main');

    const projectChanged = nextProj !== state.projectId || nextSrc !== state.sourceId || nextBr !== state.branch;
    state.projectId = nextProj;
    state.sourceId = nextSrc;
    state.branch = nextBr;

    if (projectChanged || contextDirty) {
        resetProjectScopedState();
    }

    const sp = payload?.searchParams || (typeof window !== 'undefined' ? new URLSearchParams(window.location.search) : null);
    const tabParam = sp?.get('tab');
    if (tabParam && VALID_SUB_TABS.has(tabParam)) {
        state.activeSubTab = tabParam;
    }

    contextDirty = false;
    render();

    const tasks = [loadActiveBgJobs()];
    if (state.activeSubTab === 'dms') {
        tasks.push(loadDmsDocuments());
    } else if (state.activeSubTab === 'glossary') {
        tasks.push(loadGlossary(), refreshHistory(), loadStaleDmsDocs({ skipRender: true }));
    }
    await Promise.all(tasks);
    if (state.activeSubTab === 'glossary' && isTabActive()) {
        render();
    }
}

export async function init({ container } = {}) {
    bindLifecycleCleanup();
    if (!initialized) {
        initialized = true;
        hostContainer = container || (typeof document !== 'undefined' ? document.getElementById(HOST_ID) : null);
    }
    if (!localeListenerBound && typeof window !== 'undefined') {
        localeListenerBound = true;
        window.addEventListener('pb:locale-changed', () => {
            if (isTabActive()) render();
        });
    }
}

if (PBWorkbench && typeof PBWorkbench.registerTabHooks === 'function') {
    PBWorkbench.registerTabHooks(HOST_ID, onActivate);
}

if (PBWorkbench && typeof PBWorkbench.subscribeContext === 'function') {
    PBWorkbench.subscribeContext((nextCtx) => {
        const nextProj = nextCtx?.projectId || 'default';
        const nextSrc = nextCtx?.sourceId || '';
        const nextBr = nextCtx?.branch === '%' ? 'main' : (nextCtx?.branch || 'main');
        if (nextProj === state.projectId && nextSrc === state.sourceId && nextBr === state.branch) return;

        state.projectId = nextProj;
        state.sourceId = nextSrc;
        state.branch = nextBr;
        resetProjectScopedState();

        if (isTabActive()) {
            render();
            loadActiveBgJobs();
            if (state.activeSubTab === 'dms') {
                loadDmsDocuments();
            } else if (state.activeSubTab === 'glossary') {
                Promise.all([loadGlossary(), refreshHistory(), loadStaleDmsDocs({ skipRender: true })])
                    .then(() => { if (isTabActive()) render(); });
            }
        } else {
            contextDirty = true;
        }
    });
}

const PBTranslatorStudio = {
    init,
    onActivate,
    translateText,
    switchSubTab,
    refreshHistory,
    stopPolling: stopBgJobPolling
};

if (typeof window !== 'undefined') {
    window.PBTranslatorStudio = PBTranslatorStudio;
}
if (typeof globalThis !== 'undefined') {
    globalThis.PBTranslatorStudio = PBTranslatorStudio;
}

export { PBTranslatorStudio };
export default PBTranslatorStudio;
