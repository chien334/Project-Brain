/**
 * ProjectBrain — Schema-Driven Dynamic Node Inspector & Expression Picker (Phase 3 / P3-02)
 *
 * 100% Air-Gap ES Module (zero CDN URLs, zero external dependencies, strict XSS safety).
 * Pairs cleanly with `workflow_studio.js`, `workflow_canvas.js`, and `workflow_studio.css`.
 *
 * Security invariants enforced on the UI side:
 * - All untrusted strings rendered strictly via `esc()` or `textContent`.
 * - Never embeds auth credentials in image URLs; screenshots load via authenticated
 *   `onLoadArtifactBlob(artifactId)` -> `URL.createObjectURL(blob)` with automatic revocation.
 * - Never uses direct clipboard APIs incompatible with HTTP LAN; uses `PBWorkbench?.copyText`.
 * - Disables `retry_max` for high-risk non-idempotent `client_action` steps with clear tooltip.
 * - Restricts expression picker chips strictly to `trigger.input` and upstream DAG nodes.
 */

const WEB_AE_ACTION_OPS = [
    { value: 'goto', label: 'goto — Mở URL' },
    { value: 'click', label: 'click — Nhấn phần tử' },
    { value: 'fill', label: 'fill — Điền ô nhập liệu' },
    { value: 'wait_for', label: 'wait_for — Chờ phần tử / trạng thái' },
    { value: 'extract_text', label: 'extract_text — Trích xuất văn bản' },
    { value: 'extract_table', label: 'extract_table — Trích xuất bảng dữ liệu' },
    { value: 'screenshot', label: 'screenshot — Chụp màn hình' },
];

const EXTRA_WEB_AE_OPS = [
    { value: 'select', label: 'select — Chọn dropdown' },
    { value: 'wait_selector', label: 'wait_selector — Chờ selector' },
];

const MULTILINE_FIELD_KEYS = new Set([
    'content',
    'markdown',
    'markdown_content',
    'body',
    'text',
    'instruction',
    'prompt',
    'summary',
    'query',
    'description',
    'reason',
    'notes',
    'context_markdown',
    'change_summary',
]);

const RISK_META = {
    low: { label: 'Thấp (Low)', cls: 'wf-risk-low' },
    medium: { label: 'Trung bình (Medium)', cls: 'wf-risk-medium' },
    high: { label: 'Cao (High)', cls: 'wf-risk-high' },
};

const STEP_STATUS_META = {
    pending: { label: 'Chờ chạy (Pending)', cls: 'wf-status-pending' },
    queued: { label: 'Trong hàng đợi (Queued)', cls: 'wf-status-pending' },
    waiting_approval: { label: 'Chờ phê duyệt (Waiting Approval)', cls: 'wf-status-waiting_approval' },
    leased: { label: 'Đã cấp Lease (Leased)', cls: 'wf-status-running' },
    running: { label: 'Đang chạy (Running)', cls: 'wf-status-running' },
    done: { label: 'Hoàn tất (Done)', cls: 'wf-status-done' },
    completed: { label: 'Hoàn tất (Completed)', cls: 'wf-status-done' },
    failed: { label: 'Thất bại (Failed)', cls: 'wf-status-failed' },
    killed: { label: 'Đã dừng khẩn (Killed)', cls: 'wf-status-killed' },
    cancelled: { label: 'Đã hủy (Cancelled)', cls: 'wf-status-killed' },
    skipped: { label: 'Bỏ qua (Skipped)', cls: 'wf-status-skipped' },
};

const IMAGE_MIME_TYPES = new Set([
    'image/png',
    'image/jpeg',
    'image/jpg',
    'image/webp',
]);

const IMAGE_EXT_RE = /\.(png|jpe?g|webp)$/i;

/** Track active Blob object URLs per container so re-renders never leak memory. */
const _containerBlobUrls = new WeakMap();

/**
 * Strict HTML escaping helper.
 * @param {unknown} val
 * @returns {string}
 */
export function esc(val) {
    if (val === null || val === undefined) return '';
    return String(val).replace(/[&<>'"]/g, (ch) => {
        switch (ch) {
            case '&': return '&amp;';
            case '<': return '&lt;';
            case '>': return '&gt;';
            case "'": return '&#39;';
            case '"': return '&quot;';
            default: return ch;
        }
    });
}

function cloneDeep(value) {
    if (value === null || value === undefined || typeof value !== 'object') {
        return value;
    }
    if (typeof structuredClone === 'function') {
        try {
            return structuredClone(value);
        } catch (_) {
            // Fallback to JSON deep clone for plain objects
        }
    }
    try {
        return JSON.parse(JSON.stringify(value));
    } catch (_) {
        return Array.isArray(value) ? [...value] : { ...value };
    }
}

function registerBlobUrl(containerEl, url) {
    if (!containerEl || !url) return;
    let set = _containerBlobUrls.get(containerEl);
    if (!set) {
        set = new Set();
        _containerBlobUrls.set(containerEl, set);
    }
    set.add(url);
}

/**
 * Revoke all Blob object URLs previously created for `containerEl`.
 * @param {HTMLElement | null} containerEl
 */
export function cleanupInspectorObjectUrls(containerEl) {
    if (!containerEl) return;
    const set = _containerBlobUrls.get(containerEl);
    if (!set) return;
    for (const url of set) {
        try {
            if (typeof URL !== 'undefined' && typeof URL.revokeObjectURL === 'function') {
                URL.revokeObjectURL(url);
            }
        } catch (_) {
            // Ignore revoke failures
        }
    }
    set.clear();
}

/**
 * Air-gap safe copy helper (uses PBWorkbench?.copyText; never calls restricted clipboard APIs).
 * @param {string} text
 * @param {HTMLElement | null} containerEl
 * @returns {Promise<boolean>}
 */
async function safeCopyText(text, containerEl = null) {
    const str = String(text ?? '');
    const wb = typeof globalThis !== 'undefined' ? globalThis.PBWorkbench : null;
    if (wb && typeof wb.copyText === 'function') {
        try {
            const ok = await wb.copyText(str, containerEl);
            if (ok) return true;
        } catch (_) {
            // Fall through to execCommand fallback
        }
    }
    if (typeof document === 'undefined') return false;
    const host = (containerEl && containerEl.isConnected ? containerEl : null) || document.body;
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
        return Boolean(document.execCommand && document.execCommand('copy'));
    } catch (_) {
        return false;
    } finally {
        ta.remove();
        if (prevFocus && typeof prevFocus.focus === 'function') {
            try {
                prevFocus.focus({ preventScroll: true });
            } catch (_) {
                // Ignore focus restore error
            }
        }
    }
}

function notifyToast(message, type = 'info') {
    const wb = typeof globalThis !== 'undefined' ? globalThis.PBWorkbench : null;
    if (wb && typeof wb.showToast === 'function') {
        try {
            wb.showToast(message, type);
        } catch (_) {
            // Ignore toast errors
        }
    }
}

function normalizeNodeType(node) {
    const raw = node?.node_type || node?.type || 'server_action';
    return String(raw).trim().toLowerCase();
}

function normalizeNodeId(node) {
    return String(node?.node_id || node?.id || '').trim();
}

/**
 * Derive normalized risk level (`low` | `medium` | `high`) from node & capability metadata.
 * @param {object} node
 * @param {object | null} capability
 * @returns {'low' | 'medium' | 'high'}
 */
export function sanitizeNodeRisk(node, capability = null) {
    const raw = String(
        node?.risk_level ||
        node?.config?.risk_level ||
        capability?.risk_level ||
        (normalizeNodeType(node) === 'approval'
            ? 'high'
            : normalizeNodeType(node) === 'client_action'
                ? 'medium'
                : 'low')
    ).trim().toLowerCase();
    if (raw === 'high' || raw === 'medium' || raw === 'low') return raw;
    return 'low';
}

function resolvePrimaryJsonType(propSchema) {
    if (!propSchema || typeof propSchema !== 'object') return 'string';
    const t = propSchema.type;
    if (Array.isArray(t)) {
        const nonNull = t.find((item) => item && item !== 'null');
        return nonNull || 'string';
    }
    if (typeof t === 'string' && t) return t;
    if (Array.isArray(propSchema.enum)) return 'string';
    if (propSchema.properties) return 'object';
    if (propSchema.items) return 'array';
    return 'string';
}

function humanizeFieldKey(key) {
    return String(key || '')
        .replace(/_/g, ' ')
        .replace(/\b\w/g, (c) => c.toUpperCase());
}

/**
 * Built-in fallback input schema for node types when `capability.input_schema` is absent.
 * @param {string} nodeType
 * @returns {{ properties: Record<string, object>, required: string[] }}
 */
export function getBuiltInNodeSchema(nodeType) {
    switch (String(nodeType || '').toLowerCase()) {
        case 'trigger':
            return {
                required: [],
                properties: {
                    trigger_mode: {
                        type: 'string',
                        title: 'Chế độ kích hoạt (Trigger Mode)',
                        enum: ['manual', 'mcp', 'schedule'],
                        default: 'manual',
                        description: 'Cách workflow được khởi chạy (thủ công, MCP tool hoặc định kỳ).',
                    },
                    input_schema: {
                        type: 'object',
                        title: 'Trigger Input Schema (JSON)',
                        description: 'Khai báo các trường đầu vào của workflow (trigger.input.*).',
                    },
                    sample_input: {
                        type: 'object',
                        title: 'Dữ liệu mẫu (Sample Input JSON)',
                        description: 'Giá trị mặc định khi chạy thử trên Studio.',
                    },
                },
            };
        case 'condition':
            return {
                required: ['expression'],
                properties: {
                    expression: {
                        type: 'string',
                        title: 'Biểu thức điều kiện (expr)',
                        maxLength: 512,
                    },
                    true_branch: {
                        type: 'string',
                        title: 'Nhãn nhánh Đúng (True Branch)',
                        default: 'true',
                    },
                    false_branch: {
                        type: 'string',
                        title: 'Nhãn nhánh Sai (False Branch)',
                        default: 'false',
                    },
                },
            };
        case 'switch':
            return {
                required: ['expression'],
                properties: {
                    expression: {
                        type: 'string',
                        title: 'Biểu thức định tuyến (Switch Expression)',
                        maxLength: 512,
                        description: 'VD: steps.classify.output.category hoặc trigger.input.env',
                    },
                    cases: {
                        type: 'object',
                        title: 'Bảng ánh xạ nhánh (Cases JSON)',
                        description: 'JSON map từ giá trị sang tên nhánh, VD: {"prod": "gate_prod", "dev": "fast_track"}',
                    },
                    default_branch: {
                        type: 'string',
                        title: 'Nhánh mặc định (Default Branch)',
                        default: 'default',
                    },
                },
            };
        case 'parallel':
            return {
                required: [],
                properties: {
                    max_concurrency: {
                        type: 'integer',
                        title: 'Số nhánh chạy song song tối đa',
                        minimum: 1,
                        maximum: 16,
                        default: 4,
                    },
                    fail_fast: {
                        type: 'boolean',
                        title: 'Dừng sớm khi có nhánh lỗi (Fail Fast)',
                        default: false,
                    },
                },
            };
        case 'join':
            return {
                required: [],
                properties: {
                    join_policy: {
                        type: 'string',
                        title: 'Chính sách gộp nhánh (Join Policy)',
                        enum: ['all', 'any'],
                        default: 'all',
                    },
                    fail_on_branch_error: {
                        type: 'boolean',
                        title: 'Báo lỗi nếu bất kỳ nhánh nào thất bại',
                        default: true,
                    },
                },
            };
        case 'loop':
            return {
                required: [],
                properties: {
                    max_iterations: {
                        type: 'integer',
                        title: 'Số vòng lặp tối đa (tối đa 50)',
                        minimum: 1,
                        maximum: 50,
                        default: 10,
                    },
                    items_expr: {
                        type: 'string',
                        title: 'Biểu thức danh sách lặp',
                        maxLength: 512,
                    },
                },
            };
        case 'approval':
            return {
                required: ['summary'],
                properties: {
                    summary: {
                        type: 'string',
                        title: 'Nội dung yêu cầu phê duyệt (Prompt)',
                        maxLength: 2048,
                    },
                    require_two_person: {
                        type: 'boolean',
                        title: 'Yêu cầu phê duyệt 2 người (Two-Person Control)',
                        default: false,
                    },
                    expires_in_hours: {
                        type: 'integer',
                        title: 'Thời hạn chờ phê duyệt (giờ)',
                        minimum: 1,
                        maximum: 168,
                        default: 24,
                    },
                },
            };
        case 'client_action':
            return {
                required: ['target_url', 'actions'],
                properties: {
                    target_url: {
                        type: 'string',
                        format: 'uri',
                        title: 'Target URL (Web AE / LAN)',
                        maxLength: 2048,
                    },
                    actions: {
                        type: 'array',
                        title: 'Chuỗi thao tác trình duyệt (Web AE Actions)',
                    },
                    capture_screenshot: {
                        type: 'boolean',
                        title: 'Tự động chụp màn hình kết quả',
                        default: true,
                    },
                    timeout_sec: {
                        type: 'integer',
                        title: 'Timeout thực thi (giây)',
                        minimum: 5,
                        maximum: 1800,
                        default: 180,
                    },
                },
            };
        case 'ai_kb':
            return {
                required: [],
                properties: {
                    query: {
                        type: 'string',
                        title: 'Truy vấn KB / Prompt đầu vào',
                        maxLength: 4096,
                    },
                    instruction: {
                        type: 'string',
                        title: 'Chỉ dẫn xử lý AI',
                        maxLength: 2048,
                    },
                    output_format: {
                        type: 'string',
                        title: 'Định dạng đầu ra',
                        enum: ['markdown', 'json', 'bullet_points'],
                        default: 'markdown',
                    },
                },
            };
        case 'sink':
            return {
                required: [],
                properties: {
                    output_mapping: {
                        type: 'object',
                        title: 'Ánh xạ kết quả cuối (Output Mapping JSON)',
                        description: 'Tùy chọn chọn các trường xuất ra trong run summary.',
                    },
                    notes: {
                        type: 'string',
                        title: 'Ghi chú kết thúc (Notes)',
                        maxLength: 1000,
                    },
                },
            };
        case 'server_action':
        default:
            return {
                required: [],
                properties: {
                    payload: {
                        type: 'object',
                        title: 'Tham số hành động (Payload JSON)',
                    },
                },
            };
    }
}

/**
 * Compute clickable expression chips STRICTLY from `trigger.input` and upstream nodes.
 * @param {Array<object>} upstreamNodes
 * @param {string} currentNodeId
 * @returns {Array<{ expr: string, label: string, group: string }>}
 */
export function buildUpstreamExpressions(upstreamNodes = [], currentNodeId = '') {
    const chips = [];
    const seen = new Set();
    const pushChip = (expr, label, group) => {
        if (!expr || seen.has(expr)) return;
        seen.add(expr);
        chips.push({ expr, label, group });
    };

    const nodes = Array.isArray(upstreamNodes) ? upstreamNodes : [];

    // 1. Trigger inputs (always include target_url plus any keys declared on upstream trigger node)
    const triggerKeys = [];
    const triggerNode = nodes.find((n) => normalizeNodeType(n) === 'trigger');
    if (triggerNode) {
        const schemaProps =
            triggerNode?.input?.input_schema?.properties ||
            triggerNode?.config?.input_schema?.properties ||
            triggerNode?.input_schema?.properties;
        if (schemaProps && typeof schemaProps === 'object') {
            for (const key of Object.keys(schemaProps)) {
                if (/^[a-zA-Z0-9_-]{1,64}$/.test(key)) {
                    triggerKeys.push(key);
                }
            }
        }
        const sample = triggerNode?.input?.sample_input || triggerNode?.config?.sample_input;
        if (sample && typeof sample === 'object' && !Array.isArray(sample)) {
            for (const key of Object.keys(sample)) {
                if (/^[a-zA-Z0-9_-]{1,64}$/.test(key)) {
                    triggerKeys.push(key);
                }
            }
        }
    }

    pushChip('{{trigger.input.target_url}}', 'trigger.input.target_url', 'Trigger');
    for (const key of triggerKeys.slice(0, 8)) {
        pushChip(`{{trigger.input.${key}}}`, `trigger.input.${key}`, 'Trigger');
    }

    // 2. Strict upstream step nodes (never include currentNodeId or trigger itself)
    for (const up of nodes) {
        if (!up || typeof up !== 'object') continue;
        const upId = normalizeNodeId(up);
        const upType = normalizeNodeType(up);
        if (!upId || upId === currentNodeId || upType === 'trigger') continue;
        if (!/^[a-zA-Z0-9_-]{1,64}$/.test(upId)) continue;

        const groupLabel = up.label ? `${up.label} (${upId})` : upId;
        pushChip(`{{steps.${upId}.output}}`, `steps.${upId}.output`, groupLabel);
        pushChip(`{{steps.${upId}.status}}`, `steps.${upId}.status`, groupLabel);

        // Optional well-known output properties if declared on upstream node/capability
        const outProps = up?.output_schema?.properties || up?.capability?.output_schema?.properties;
        if (outProps && typeof outProps === 'object') {
            const propNames = Object.keys(outProps)
                .filter((k) => /^[a-zA-Z0-9_-]{1,64}$/.test(k))
                .slice(0, 3);
            for (const propName of propNames) {
                pushChip(
                    `{{steps.${upId}.output.${propName}}}`,
                    `steps.${upId}.output.${propName}`,
                    groupLabel
                );
            }
        }
    }

    return chips;
}

function formatBytes(bytes) {
    const n = Number(bytes);
    if (!Number.isFinite(n) || n < 0) return '';
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
    return `${(n / (1024 * 1024)).toFixed(2)} MB`;
}

function toEpochMs(val) {
    if (val === null || val === undefined || val === '') return null;
    if (typeof val === 'number' && Number.isFinite(val)) {
        // Python time.time() uses seconds (< 1e12), JS uses ms (>= 1e12)
        return val < 1e12 ? val * 1000 : val;
    }
    const parsed = Date.parse(String(val));
    return Number.isFinite(parsed) ? parsed : null;
}

function formatStepDuration(stepRun) {
    if (!stepRun || typeof stepRun !== 'object') return '—';
    if (typeof stepRun.duration_ms === 'number' && Number.isFinite(stepRun.duration_ms)) {
        const ms = Math.max(0, stepRun.duration_ms);
        return ms < 1000 ? `${Math.round(ms)} ms` : `${(ms / 1000).toFixed(2)} s`;
    }
    const startMs = toEpochMs(stepRun.started_at);
    const endMs = toEpochMs(stepRun.finished_at);
    if (startMs !== null && endMs !== null && endMs >= startMs) {
        const diff = endMs - startMs;
        return diff < 1000 ? `${Math.round(diff)} ms` : `${(diff / 1000).toFixed(2)} s`;
    }
    if (startMs !== null && (stepRun.status === 'running' || stepRun.status === 'leased')) {
        const elapsed = Math.max(0, Date.now() - startMs);
        return `${(elapsed / 1000).toFixed(1)} s (đang chạy)`;
    }
    return '—';
}

function isImageArtifact(artifact) {
    if (!artifact || typeof artifact !== 'object') return false;
    const ct = String(artifact.content_type || artifact.mime_type || '').trim().toLowerCase();
    if (IMAGE_MIME_TYPES.has(ct)) return true;
    const fname = String(artifact.filename || artifact.name || '').trim();
    if (IMAGE_EXT_RE.test(fname)) return true;
    if (artifact.kind === 'screenshot' || artifact._fromScreenshotField) return true;
    return false;
}

function collectStepArtifacts(stepRun) {
    const result = [];
    const seen = new Set();
    const rawList = Array.isArray(stepRun?.artifacts) ? stepRun.artifacts : [];

    for (const item of rawList) {
        if (typeof item === 'string' && item.trim()) {
            const id = item.trim();
            if (!seen.has(id)) {
                seen.add(id);
                result.push({
                    artifact_id: id,
                    filename: id,
                    content_type: 'image/png',
                    size_bytes: null,
                });
            }
        } else if (item && typeof item === 'object') {
            const id = String(item.artifact_id || item.id || '').trim();
            if (!id || seen.has(id)) continue;
            seen.add(id);
            result.push({
                artifact_id: id,
                filename: String(item.filename || item.name || id),
                content_type: String(item.content_type || item.mime_type || ''),
                size_bytes: item.size_bytes ?? item.bytes ?? null,
                kind: item.kind || null,
            });
        }
    }

    const outShotId = stepRun?.output?.screenshot_artifact_id;
    if (typeof outShotId === 'string' && outShotId.trim() && !seen.has(outShotId.trim())) {
        const id = outShotId.trim();
        seen.add(id);
        result.push({
            artifact_id: id,
            filename: `${id}.png`,
            content_type: 'image/png',
            size_bytes: null,
            _fromScreenshotField: true,
        });
    }

    return result;
}

function formatLogLine(entry) {
    if (typeof entry === 'string') return entry;
    if (!entry || typeof entry !== 'object') return String(entry ?? '');
    const parts = [];
    if (entry.ts || entry.timestamp || entry.created_at) {
        const rawTs = entry.ts || entry.timestamp || entry.created_at;
        const ms = toEpochMs(rawTs);
        if (ms !== null) {
            const d = new Date(ms);
            const hh = String(d.getHours()).padStart(2, '0');
            const mm = String(d.getMinutes()).padStart(2, '0');
            const ss = String(d.getSeconds()).padStart(2, '0');
            parts.push(`[${hh}:${mm}:${ss}]`);
        } else {
            parts.push(`[${String(rawTs)}]`);
        }
    }
    if (entry.level) {
        parts.push(`[${String(entry.level).toUpperCase()}]`);
    }
    const body = entry.message ?? entry.msg ?? entry.text ?? JSON.stringify(entry);
    parts.push(String(body));
    return parts.join(' ');
}

function createEmptyIconSvg() {
    return `<svg class="wf-empty-icon" viewBox="0 0 24 24" width="32" height="32" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="4" width="7" height="6" rx="1.5"></rect><rect x="14" y="14" width="7" height="6" rx="1.5"></rect><path d="M10 7h3a2 2 0 0 1 2 2v5"></path><path d="M6.5 14v3.5A1.5 1.5 0 0 0 8 19h2"></path></svg>`;
}

function createFieldWrapper(labelText, { required = false, hint = '', htmlFor = '' } = {}) {
    const field = document.createElement('div');
    field.className = 'wf-field';

    const label = document.createElement('label');
    label.className = 'wf-field-label';
    if (htmlFor) label.setAttribute('for', htmlFor);
    label.textContent = labelText;

    if (required) {
        const star = document.createElement('span');
        star.className = 'wf-field-required';
        star.setAttribute('aria-hidden', 'true');
        star.textContent = ' *';
        label.appendChild(star);
    }

    field.appendChild(label);

    let hintEl = null;
    if (hint) {
        hintEl = document.createElement('div');
        hintEl.className = 'wf-field-hint';
        hintEl.textContent = hint;
    }

    return { field, label, hintEl };
}

function insertAtCursor(inputEl, text) {
    if (!inputEl || inputEl.disabled || inputEl.readOnly) return false;
    const current = String(inputEl.value ?? '');
    const start = typeof inputEl.selectionStart === 'number' ? inputEl.selectionStart : current.length;
    const end = typeof inputEl.selectionEnd === 'number' ? inputEl.selectionEnd : current.length;
    const nextVal = current.slice(0, start) + text + current.slice(end);
    inputEl.value = nextVal;
    const caret = start + text.length;
    try {
        inputEl.focus({ preventScroll: true });
        if (typeof inputEl.setSelectionRange === 'function') {
            inputEl.setSelectionRange(caret, caret);
        }
    } catch (_) {
        // Ignore selection errors on unsupported input types
    }
    inputEl.dispatchEvent(new Event('input', { bubbles: true }));
    return true;
}

/**
 * Render the structured Web AE Action Steps Builder (`.wf-actions-builder`).
 */
function renderWebAeActionsBuilder({
    fieldKey,
    initialActions,
    readOnly,
    onUpdateActions,
    onTrackFocus,
}) {
    const wrap = document.createElement('div');
    wrap.className = 'wf-actions-builder';
    wrap.dataset.fieldKey = fieldKey;

    let actions = Array.isArray(initialActions)
        ? initialActions.map((row) => (row && typeof row === 'object' ? cloneDeep(row) : { op: 'click' }))
        : [];

    const listEl = document.createElement('div');
    listEl.className = 'wf-actions-list';
    wrap.appendChild(listEl);

    const emit = () => {
        const cleaned = actions.map((item) => {
            const out = { op: String(item.op || 'click') };
            if (item.selector !== undefined && String(item.selector).trim() !== '') {
                out.selector = String(item.selector);
            }
            if (item.value !== undefined && String(item.value) !== '') {
                out.value = String(item.value);
            }
            // Preserve optional advanced action properties if present (url, key, state, timeout_ms)
            for (const extraKey of ['url', 'key', 'state', 'timeout_ms']) {
                if (item[extraKey] !== undefined && item[extraKey] !== '') {
                    out[extraKey] = item[extraKey];
                }
            }
            return out;
        });
        onUpdateActions(cleaned);
    };

    const getPlaceholders = (op) => {
        switch (op) {
            case 'goto':
                return {
                    selector: 'Không cần selector (tùy chọn)',
                    value: 'https://ae-dev.hospital.local/... hoặc {{trigger.input.target_url}}',
                };
            case 'click':
                return {
                    selector: 'CSS Selector (vd: button#submit-btn)',
                    value: 'Tùy chọn (để trống)',
                };
            case 'fill':
                return {
                    selector: 'CSS Selector ô nhập (vd: input[name="code"])',
                    value: 'Giá trị điền hoặc {{trigger.input.*}}',
                };
            case 'wait_for':
            case 'wait_selector':
                return {
                    selector: 'CSS Selector cần chờ (vd: .table-loaded)',
                    value: 'Trạng thái / thời gian chờ (tùy chọn)',
                };
            case 'extract_text':
                return {
                    selector: 'CSS Selector vùng văn bản (vd: main, .summary)',
                    value: 'Tên khóa lưu output (tùy chọn)',
                };
            case 'extract_table':
                return {
                    selector: 'CSS Selector bảng (vd: table.report-grid)',
                    value: 'Tên khóa lưu output (tùy chọn)',
                };
            case 'screenshot':
                return {
                    selector: 'Selector vùng chụp (để trống = toàn trang)',
                    value: 'Tên tệp ảnh (tùy chọn)',
                };
            default:
                return {
                    selector: 'CSS Selector',
                    value: 'Giá trị / Tham số',
                };
        }
    };

    const renderRows = () => {
        listEl.innerHTML = '';
        if (actions.length === 0) {
            const empty = document.createElement('div');
            empty.className = 'wf-actions-empty';
            empty.textContent = 'Chưa có bước hành động nào. Nhấn "+ Thêm bước" để thêm thao tác Web AE.';
            listEl.appendChild(empty);
            return;
        }

        actions.forEach((row, idx) => {
            const rowEl = document.createElement('div');
            rowEl.className = 'wf-action-row';
            rowEl.dataset.index = String(idx);

            const topBar = document.createElement('div');
            topBar.className = 'wf-action-row-head';

            const idxBadge = document.createElement('span');
            idxBadge.className = 'wf-action-index';
            idxBadge.textContent = `#${idx + 1}`;
            topBar.appendChild(idxBadge);

            const opSelect = document.createElement('select');
            opSelect.className = 'wf-select wf-action-op';
            opSelect.setAttribute('aria-label', `Action ${idx + 1} operation`);
            opSelect.disabled = Boolean(readOnly);

            const currentOp = String(row.op || 'click');
            const opOptions = [...WEB_AE_ACTION_OPS];
            if (!opOptions.some((o) => o.value === currentOp)) {
                const extraMatch = EXTRA_WEB_AE_OPS.find((o) => o.value === currentOp);
                opOptions.push(extraMatch || { value: currentOp, label: currentOp });
            }
            for (const opt of opOptions) {
                const optEl = document.createElement('option');
                optEl.value = opt.value;
                optEl.textContent = opt.label;
                if (opt.value === currentOp) optEl.selected = true;
                opSelect.appendChild(optEl);
            }
            topBar.appendChild(opSelect);

            if (!readOnly) {
                const controls = document.createElement('div');
                controls.className = 'wf-action-controls';

                const upBtn = document.createElement('button');
                upBtn.type = 'button';
                upBtn.className = 'wf-btn wf-btn-xs wf-action-move-up';
                upBtn.title = 'Di chuyển lên';
                upBtn.setAttribute('aria-label', `Di chuyển bước ${idx + 1} lên`);
                upBtn.textContent = '↑';
                upBtn.disabled = idx === 0;
                upBtn.addEventListener('click', () => {
                    if (idx <= 0) return;
                    const tmp = actions[idx - 1];
                    actions[idx - 1] = actions[idx];
                    actions[idx] = tmp;
                    renderRows();
                    emit();
                });

                const downBtn = document.createElement('button');
                downBtn.type = 'button';
                downBtn.className = 'wf-btn wf-btn-xs wf-action-move-down';
                downBtn.title = 'Di chuyển xuống';
                downBtn.setAttribute('aria-label', `Di chuyển bước ${idx + 1} xuống`);
                downBtn.textContent = '↓';
                downBtn.disabled = idx === actions.length - 1;
                downBtn.addEventListener('click', () => {
                    if (idx >= actions.length - 1) return;
                    const tmp = actions[idx + 1];
                    actions[idx + 1] = actions[idx];
                    actions[idx] = tmp;
                    renderRows();
                    emit();
                });

                const delBtn = document.createElement('button');
                delBtn.type = 'button';
                delBtn.className = 'wf-btn wf-btn-xs wf-btn-danger wf-action-remove';
                delBtn.title = 'Xóa bước';
                delBtn.setAttribute('aria-label', `Xóa bước ${idx + 1}`);
                delBtn.textContent = '×';
                delBtn.addEventListener('click', () => {
                    actions.splice(idx, 1);
                    renderRows();
                    emit();
                });

                controls.appendChild(upBtn);
                controls.appendChild(downBtn);
                controls.appendChild(delBtn);
                topBar.appendChild(controls);
            }

            rowEl.appendChild(topBar);

            const fieldsGrid = document.createElement('div');
            fieldsGrid.className = 'wf-action-row-fields';
            const placeholders = getPlaceholders(currentOp);

            const selInput = document.createElement('input');
            selInput.type = 'text';
            selInput.className = 'wf-input wf-action-selector';
            selInput.value = String(row.selector ?? '');
            selInput.placeholder = placeholders.selector;
            selInput.setAttribute('aria-label', `Bước ${idx + 1} selector`);
            selInput.disabled = Boolean(readOnly);
            selInput.addEventListener('focus', () => onTrackFocus(selInput));
            selInput.addEventListener('input', () => {
                actions[idx].selector = selInput.value;
                emit();
            });

            const valInput = document.createElement('input');
            valInput.type = 'text';
            valInput.className = 'wf-input wf-action-value';
            valInput.value = String(row.value ?? row.url ?? '');
            valInput.placeholder = placeholders.value;
            valInput.setAttribute('aria-label', `Bước ${idx + 1} value`);
            valInput.disabled = Boolean(readOnly);
            valInput.addEventListener('focus', () => onTrackFocus(valInput));
            valInput.addEventListener('input', () => {
                actions[idx].value = valInput.value;
                if (actions[idx].op === 'goto' && 'url' in actions[idx]) {
                    actions[idx].url = valInput.value;
                }
                emit();
            });

            opSelect.addEventListener('change', () => {
                actions[idx].op = opSelect.value;
                const nextPh = getPlaceholders(opSelect.value);
                selInput.placeholder = nextPh.selector;
                valInput.placeholder = nextPh.value;
                emit();
            });

            fieldsGrid.appendChild(selInput);
            fieldsGrid.appendChild(valInput);
            rowEl.appendChild(fieldsGrid);

            listEl.appendChild(rowEl);
        });
    };

    renderRows();

    if (!readOnly) {
        const footer = document.createElement('div');
        footer.className = 'wf-actions-footer';

        const addBtn = document.createElement('button');
        addBtn.type = 'button';
        addBtn.className = 'wf-btn wf-btn-sm wf-actions-add-btn';
        addBtn.textContent = '+ Thêm bước hành động';
        addBtn.addEventListener('click', () => {
            if (actions.length >= 50) {
                notifyToast('Tối đa 50 bước hành động cho mỗi node Web AE.', 'warning');
                return;
            }
            actions.push({ op: 'click', selector: '', value: '' });
            renderRows();
            emit();
        });

        footer.appendChild(addBtn);
        wrap.appendChild(footer);
    }

    return wrap;
}

/**
 * Render the Live Step Execution Result Panel when `stepRun` is provided.
 */
function renderStepRunPanel({
    containerEl,
    stepRun,
    onLoadArtifactBlob,
}) {
    const panel = document.createElement('section');
    panel.className = 'wf-inspector-section wf-inspector-run-panel';
    panel.setAttribute('aria-label', 'Live Step Execution Result');

    const statusKey = String(stepRun.status || 'pending').trim().toLowerCase();
    const statusInfo = STEP_STATUS_META[statusKey] || {
        label: statusKey,
        cls: 'wf-status-pending',
    };

    // Header
    const head = document.createElement('div');
    head.className = 'wf-section-head';

    const title = document.createElement('h4');
    title.className = 'wf-section-title';
    title.textContent = 'Kết quả chạy thực tế (Step Run)';
    head.appendChild(title);

    const statusBadge = document.createElement('span');
    statusBadge.className = `wf-badge wf-status-badge ${statusInfo.cls}`;
    statusBadge.textContent = statusInfo.label;
    head.appendChild(statusBadge);
    panel.appendChild(head);

    // Summary metrics grid
    const metaGrid = document.createElement('div');
    metaGrid.className = 'wf-run-meta-grid';

    const metaPairs = [
        ['Client thực thi', stepRun.assigned_client_id || 'Server / Built-in'],
        ['Thời lượng', formatStepDuration(stepRun)],
        ['Lần thử (Attempt)', `#${stepRun.attempt || 1}`],
    ];
    for (const [k, v] of metaPairs) {
        const item = document.createElement('div');
        item.className = 'wf-run-meta-item';
        const kEl = document.createElement('span');
        kEl.className = 'wf-run-meta-key';
        kEl.textContent = k;
        const vEl = document.createElement('span');
        vEl.className = 'wf-run-meta-val';
        vEl.textContent = String(v);
        item.appendChild(kEl);
        item.appendChild(vEl);
        metaGrid.appendChild(item);
    }
    panel.appendChild(metaGrid);

    // DLP-masked Error Detail
    if (stepRun.error_code || stepRun.error_detail) {
        const errBox = document.createElement('div');
        errBox.className = 'wf-run-error';
        errBox.setAttribute('role', 'alert');

        if (stepRun.error_code) {
            const errCode = document.createElement('div');
            errCode.className = 'wf-run-error-code';
            errCode.textContent = `Mã lỗi: ${stepRun.error_code}`;
            errBox.appendChild(errCode);
        }
        if (stepRun.error_detail) {
            const errDetail = document.createElement('div');
            errDetail.className = 'wf-run-error-detail';
            errDetail.textContent = String(stepRun.error_detail);
            errBox.appendChild(errDetail);
        }
        panel.appendChild(errBox);
    }

    // Collapsible Formatted JSON Output
    if (stepRun.output !== undefined && stepRun.output !== null) {
        const formattedOut =
            typeof stepRun.output === 'string'
                ? stepRun.output
                : JSON.stringify(stepRun.output, null, 2);

        const details = document.createElement('details');
        details.className = 'wf-run-details';
        details.open = true;

        const summary = document.createElement('summary');
        summary.className = 'wf-run-details-summary';

        const sumLabel = document.createElement('span');
        sumLabel.textContent = 'Output JSON (đã DLP-mask)';
        summary.appendChild(sumLabel);

        const copyBtn = document.createElement('button');
        copyBtn.type = 'button';
        copyBtn.className = 'wf-btn wf-btn-xs wf-copy-json-btn';
        copyBtn.textContent = 'Sao chép JSON';
        copyBtn.addEventListener('click', async (ev) => {
            ev.preventDefault();
            ev.stopPropagation();
            const ok = await safeCopyText(formattedOut, containerEl);
            copyBtn.textContent = ok ? 'Đã sao chép' : 'Không sao chép được';
            if (ok) notifyToast('Đã sao chép Output JSON.', 'success');
            setTimeout(() => {
                copyBtn.textContent = 'Sao chép JSON';
            }, 1800);
        });
        summary.appendChild(copyBtn);
        details.appendChild(summary);

        const pre = document.createElement('pre');
        pre.className = 'wf-json-pre';
        pre.textContent = formattedOut;
        details.appendChild(pre);
        panel.appendChild(details);
    }

    // Optional Collapsible Resolved Input (DLP-masked)
    if (stepRun.resolved_input && typeof stepRun.resolved_input === 'object') {
        const detailsIn = document.createElement('details');
        detailsIn.className = 'wf-run-details';
        detailsIn.open = false;

        const summaryIn = document.createElement('summary');
        summaryIn.className = 'wf-run-details-summary';
        summaryIn.textContent = 'Input đã phân giải (Resolved Input — DLP-masked)';
        detailsIn.appendChild(summaryIn);

        const preIn = document.createElement('pre');
        preIn.className = 'wf-json-pre';
        preIn.textContent = JSON.stringify(stepRun.resolved_input, null, 2);
        detailsIn.appendChild(preIn);
        panel.appendChild(detailsIn);
    }

    // Live Log Console Lines (.wf-run-logs)
    const rawLogs = Array.isArray(stepRun.logs_tail)
        ? stepRun.logs_tail
        : Array.isArray(stepRun.logs)
            ? stepRun.logs
            : [];
    if (rawLogs.length > 0) {
        const logBlock = document.createElement('div');
        logBlock.className = 'wf-run-logs-block';

        const logTitle = document.createElement('div');
        logTitle.className = 'wf-field-label';
        logTitle.textContent = `Nhật ký thực thi (${rawLogs.length} dòng)`;
        logBlock.appendChild(logTitle);

        const logConsole = document.createElement('div');
        logConsole.className = 'wf-run-logs';
        logConsole.setAttribute('role', 'log');

        for (const entry of rawLogs) {
            const lineEl = document.createElement('div');
            lineEl.className = 'wf-run-log-line';
            lineEl.textContent = formatLogLine(entry);
            logConsole.appendChild(lineEl);
        }

        logBlock.appendChild(logConsole);
        panel.appendChild(logBlock);
    }

    // Authenticated Artifacts & Screenshots
    const artifacts = collectStepArtifacts(stepRun);
    if (artifacts.length > 0) {
        const artSection = document.createElement('div');
        artSection.className = 'wf-run-artifacts';

        const artTitle = document.createElement('div');
        artTitle.className = 'wf-field-label';
        artTitle.textContent = `Tệp đính kèm & Ảnh chụp (${artifacts.length})`;
        artSection.appendChild(artTitle);

        for (const art of artifacts) {
            const card = document.createElement('div');
            card.className = 'wf-artifact-card';
            card.dataset.artifactId = art.artifact_id;

            const infoRow = document.createElement('div');
            infoRow.className = 'wf-artifact-row';

            const infoText = document.createElement('div');
            infoText.className = 'wf-artifact-info';

            const nameEl = document.createElement('span');
            nameEl.className = 'wf-artifact-name';
            nameEl.textContent = art.filename;
            infoText.appendChild(nameEl);

            const metaParts = [];
            if (art.content_type) metaParts.push(art.content_type);
            const sizeStr = formatBytes(art.size_bytes);
            if (sizeStr) metaParts.push(sizeStr);
            if (metaParts.length > 0) {
                const subEl = document.createElement('span');
                subEl.className = 'wf-artifact-meta';
                subEl.textContent = metaParts.join(' · ');
                infoText.appendChild(subEl);
            }
            infoRow.appendChild(infoText);

            const previewHost = document.createElement('div');
            previewHost.className = 'wf-artifact-preview';

            const isImg = isImageArtifact(art);
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.className = 'wf-btn wf-btn-sm wf-artifact-preview-btn';
            btn.textContent = isImg ? 'Xem ảnh chụp' : 'Tải tệp xác thực';
            btn.disabled = typeof onLoadArtifactBlob !== 'function';
            if (typeof onLoadArtifactBlob !== 'function') {
                btn.title = 'Chưa kết nối trình tải artifact xác thực.';
            }

            btn.addEventListener('click', async () => {
                if (typeof onLoadArtifactBlob !== 'function') return;
                btn.disabled = true;
                const origText = btn.textContent;
                btn.textContent = 'Đang tải...';
                previewHost.innerHTML = '';

                try {
                    const loaded = await onLoadArtifactBlob(art.artifact_id, art);
                    let objectUrl = null;
                    let blobObj = null;

                    if (typeof Blob !== 'undefined' && loaded instanceof Blob) {
                        blobObj = loaded;
                    } else if (loaded && typeof loaded === 'object' && typeof Blob !== 'undefined' && loaded.blob instanceof Blob) {
                        blobObj = loaded.blob;
                    } else if (loaded && typeof loaded.blob === 'function') {
                        blobObj = await loaded.blob();
                    } else if (typeof loaded === 'string' && loaded.startsWith('blob:')) {
                        objectUrl = loaded;
                    }

                    if (!objectUrl && blobObj) {
                        objectUrl = URL.createObjectURL(blobObj);
                    }

                    if (!objectUrl || !objectUrl.startsWith('blob:')) {
                        throw new Error('Artifact response did not produce a safe Blob URL.');
                    }

                    registerBlobUrl(containerEl, objectUrl);

                    if (isImg) {
                        const img = document.createElement('img');
                        img.className = 'wf-artifact-img';
                        img.src = objectUrl;
                        img.alt = art.filename || 'Workflow screenshot';
                        img.loading = 'lazy';
                        previewHost.appendChild(img);
                        btn.textContent = 'Tải lại ảnh chụp';
                    } else {
                        const dlLink = document.createElement('a');
                        dlLink.className = 'wf-btn wf-btn-xs';
                        dlLink.href = objectUrl;
                        dlLink.download = art.filename || art.artifact_id;
                        dlLink.textContent = `Lưu ${art.filename || art.artifact_id}`;
                        previewHost.appendChild(dlLink);
                        btn.textContent = origText;
                    }
                } catch (err) {
                    const errMsg = document.createElement('div');
                    errMsg.className = 'wf-field-error';
                    errMsg.textContent = `Không thể tải artifact: ${err?.message || 'Lỗi xác thực hoặc không tồn tại.'}`;
                    previewHost.appendChild(errMsg);
                    btn.textContent = origText;
                } finally {
                    btn.disabled = false;
                }
            });

            infoRow.appendChild(btn);
            card.appendChild(infoRow);
            card.appendChild(previewHost);
            artSection.appendChild(card);
        }

        panel.appendChild(artSection);
    }

    return panel;
}

/**
 * Render the Schema-Driven Dynamic Node Inspector into `containerEl`.
 *
 * @param {HTMLElement} containerEl
 * @param {object} [options]
 * @param {object | null} [options.node]
 * @param {object | null} [options.capability]
 * @param {Array<object>} [options.upstreamNodes]
 * @param {object | null} [options.stepRun]
 * @param {boolean} [options.readOnly]
 * @param {(updatedNode: object) => void} [options.onChangeNode]
 * @param {(nodeId: string, node: object) => void} [options.onDeleteNode]
 * @param {(artifactId: string, artifact?: object) => Promise<Blob | string>} [options.onLoadArtifactBlob]
 */
export function renderNodeInspector(
    containerEl,
    {
        node = null,
        capability = null,
        upstreamNodes = [],
        stepRun = null,
        readOnly = false,
        onChangeNode = null,
        onDeleteNode = null,
        onLoadArtifactBlob = null,
    } = {}
) {
    if (!containerEl) return;

    // Revoke previously allocated Blob URLs for this inspector container before re-rendering.
    cleanupInspectorObjectUrls(containerEl);
    containerEl.innerHTML = '';

    // 1. Empty State
    if (!node || typeof node !== 'object') {
        const emptyEl = document.createElement('div');
        emptyEl.className = 'wf-inspector-empty';
        emptyEl.innerHTML = `${createEmptyIconSvg()}<div class="wf-inspector-empty-title">${esc('Chưa chọn Node')}</div><p class="wf-inspector-empty-text">${esc('Chọn một Node trên Canvas để cấu hình tham số hoặc xem kết quả chạy thực tế.')}</p><p class="wf-inspector-empty-sub">${esc('Select a node on the canvas to configure parameters or inspect live execution results.')}</p>`;
        containerEl.appendChild(emptyEl);
        return;
    }

    const draft = cloneDeep(node);
    if (!draft.input || typeof draft.input !== 'object' || Array.isArray(draft.input)) {
        draft.input = {};
    }
    if (!draft.config || typeof draft.config !== 'object' || Array.isArray(draft.config)) {
        draft.config = {};
    }

    const nodeId = normalizeNodeId(draft);
    const nodeType = normalizeNodeType(draft);
    const capabilityId = String(draft.capability_id || capability?.capability_id || '').trim();
    const riskLevel = sanitizeNodeRisk(draft, capability);
    const riskInfo = RISK_META[riskLevel] || RISK_META.low;
    const isIdempotent = Boolean(
        draft.idempotent ?? draft.config.idempotent ?? capability?.idempotent ?? (nodeType !== 'client_action')
    );

    const root = document.createElement('div');
    root.className = 'wf-inspector-root';
    root.dataset.nodeId = nodeId;
    root.dataset.nodeType = nodeType;

    let lastFocusedInput = null;
    const trackFocus = (el) => {
        if (el && !el.disabled && !el.readOnly) {
            lastFocusedInput = el;
        }
    };

    const emitChange = () => {
        if (readOnly || typeof onChangeNode !== 'function') return;
        onChangeNode(cloneDeep(draft));
    };

    // 2. Header (Editable Label, Read-Only node_id & node_type/capability_id, Risk Badge, Delete)
    const header = document.createElement('header');
    header.className = 'wf-inspector-header';

    const titleRow = document.createElement('div');
    titleRow.className = 'wf-inspector-title-row';

    const labelInput = document.createElement('input');
    labelInput.type = 'text';
    labelInput.className = 'wf-input wf-inspector-label-input';
    labelInput.value = String(draft.label || capability?.display_name || capability?.title || nodeId || '');
    labelInput.placeholder = 'Tên hiển thị của Node...';
    labelInput.setAttribute('aria-label', 'Node Label');
    labelInput.disabled = Boolean(readOnly);
    labelInput.addEventListener('input', () => {
        draft.label = labelInput.value;
        emitChange();
    });
    titleRow.appendChild(labelInput);

    if (!readOnly && typeof onDeleteNode === 'function') {
        const delBtn = document.createElement('button');
        delBtn.type = 'button';
        delBtn.className = 'wf-btn wf-btn-danger wf-btn-sm wf-inspector-delete-btn';
        delBtn.textContent = 'Xóa Node';
        delBtn.title = 'Xóa node này khỏi DAG';
        delBtn.addEventListener('click', () => {
            onDeleteNode(nodeId, cloneDeep(draft));
        });
        titleRow.appendChild(delBtn);
    }
    header.appendChild(titleRow);

    const badgesRow = document.createElement('div');
    badgesRow.className = 'wf-inspector-badges';

    if (nodeId) {
        const idBadge = document.createElement('span');
        idBadge.className = 'wf-badge wf-badge-mono';
        idBadge.title = 'Node ID (chỉ đọc)';
        idBadge.textContent = `id: ${nodeId}`;
        badgesRow.appendChild(idBadge);
    }

    const typeBadge = document.createElement('span');
    typeBadge.className = 'wf-badge wf-badge-type';
    typeBadge.title = 'Loại Node (node_type)';
    typeBadge.textContent = nodeType;
    badgesRow.appendChild(typeBadge);

    if (capabilityId) {
        const capBadge = document.createElement('span');
        capBadge.className = 'wf-badge wf-badge-cap';
        capBadge.title = 'Capability ID';
        capBadge.textContent = capabilityId;
        badgesRow.appendChild(capBadge);
    }

    const riskBadge = document.createElement('span');
    riskBadge.className = `wf-badge wf-risk-badge ${riskInfo.cls}`;
    riskBadge.title = `Mức độ rủi ro: ${riskLevel}`;
    riskBadge.textContent = `Rủi ro: ${riskInfo.label}`;
    badgesRow.appendChild(riskBadge);

    header.appendChild(badgesRow);

    if (capability?.description) {
        const descEl = document.createElement('p');
        descEl.className = 'wf-inspector-desc';
        descEl.textContent = String(capability.description);
        header.appendChild(descEl);
    }

    root.appendChild(header);

    // 4. Upstream-Only Expression Chips (.wf-expr-chips)
    const exprChips = buildUpstreamExpressions(upstreamNodes, nodeId);
    if (exprChips.length > 0 && nodeType !== 'trigger') {
        const exprSection = document.createElement('section');
        exprSection.className = 'wf-inspector-section wf-expr-section';

        const exprHead = document.createElement('div');
        exprHead.className = 'wf-section-head';
        const exprTitle = document.createElement('h4');
        exprTitle.className = 'wf-section-title';
        exprTitle.textContent = 'Biến đầu vào từ Upstream (Expression Picker)';
        exprHead.appendChild(exprTitle);
        exprSection.appendChild(exprHead);

        const exprHint = document.createElement('div');
        exprHint.className = 'wf-field-hint';
        exprHint.textContent = readOnly
            ? 'Nhấn chip để sao chép biểu thức (chế độ chỉ đọc).'
            : 'Nhấn chip để chèn vào ô đang nhập (chỉ liệt kê Trigger & các Node đứng trước).';
        exprSection.appendChild(exprHint);

        const chipsWrap = document.createElement('div');
        chipsWrap.className = 'wf-expr-chips';

        for (const chip of exprChips) {
            const chipBtn = document.createElement('button');
            chipBtn.type = 'button';
            chipBtn.className = 'wf-expr-chip';
            chipBtn.dataset.expr = chip.expr;
            chipBtn.title = `${chip.group}: ${chip.expr}`;
            chipBtn.textContent = chip.expr;
            chipBtn.addEventListener('click', async () => {
                if (readOnly) {
                    const ok = await safeCopyText(chip.expr, containerEl);
                    if (ok) notifyToast(`Đã sao chép ${chip.expr}`, 'info');
                    return;
                }
                let target = lastFocusedInput;
                if (!target || !target.isConnected || target.disabled || target.readOnly) {
                    target = root.querySelector(
                        '.wf-inspector-form input[type="text"]:not(:disabled):not([readonly]), .wf-inspector-form textarea:not(:disabled):not([readonly])'
                    );
                }
                if (target) {
                    insertAtCursor(target, chip.expr);
                } else {
                    const ok = await safeCopyText(chip.expr, containerEl);
                    if (ok) notifyToast(`Đã sao chép ${chip.expr}`, 'info');
                }
            });
            chipsWrap.appendChild(chipBtn);
        }

        exprSection.appendChild(chipsWrap);
        root.appendChild(exprSection);
    }

    // 3. JSON Schema-Driven Dynamic Form
    const form = document.createElement('form');
    form.className = 'wf-inspector-form';
    form.setAttribute('novalidate', '');
    form.addEventListener('submit', (ev) => ev.preventDefault());

    const schemaObj =
        capability?.input_schema && typeof capability.input_schema === 'object' && capability.input_schema.properties
            ? capability.input_schema
            : getBuiltInNodeSchema(nodeType);

    const properties =
        schemaObj?.properties && typeof schemaObj.properties === 'object' ? schemaObj.properties : {};
    const requiredSet = new Set(Array.isArray(schemaObj?.required) ? schemaObj.required : []);
    const handledKeys = new Set();

    // Special built-in block for `condition` nodes (`expr` with safe syntax hint)
    if (nodeType === 'condition') {
        const condSec = document.createElement('section');
        condSec.className = 'wf-inspector-section';

        const condId = `wf-cond-expr-${nodeId}`;
        const { field, hintEl } = createFieldWrapper('Biểu thức điều kiện (expr)', {
            required: true,
            htmlFor: condId,
            hint: 'Cú pháp an toàn (INV-WF-10, không eval): ==, !=, <, <=, >, >=, in, contains, startswith, endswith, exists, and, or, not. VD: steps.web_ae_step.output.status == "ok"',
        });

        const exprInput = document.createElement('input');
        exprInput.id = condId;
        exprInput.type = 'text';
        exprInput.className = 'wf-input wf-mono-input';
        exprInput.dataset.field = 'condition-expr';
        exprInput.placeholder = 'steps.web_ae_step.output.status == "ok"';
        exprInput.disabled = Boolean(readOnly);
        exprInput.value = String(
            draft.config.expr ??
            draft.input.expression ??
            draft.input.expr ??
            draft.input.condition ??
            ''
        );
        exprInput.addEventListener('focus', () => trackFocus(exprInput));
        exprInput.addEventListener('input', () => {
            const val = exprInput.value;
            draft.config.expr = val;
            if ('condition' in properties && !('expression' in properties)) {
                draft.input.condition = val;
            } else {
                draft.input.expression = val;
            }
            emitChange();
        });

        field.appendChild(exprInput);
        if (hintEl) field.appendChild(hintEl);
        condSec.appendChild(field);
        form.appendChild(condSec);

        handledKeys.add('expr');
        handledKeys.add('expression');
        handledKeys.add('condition');
    }

    // Special built-in block for `approval` nodes (`prompt` + `require_two_person`)
    if (nodeType === 'approval') {
        const appSec = document.createElement('section');
        appSec.className = 'wf-inspector-section';

        const promptId = `wf-approval-prompt-${nodeId}`;
        const { field: promptField, hintEl: promptHint } = createFieldWrapper(
            'Nội dung yêu cầu phê duyệt (prompt)',
            {
                required: true,
                htmlFor: promptId,
                hint: 'Hiển thị cho Admin/PM trong Approval Inbox trước khi cho phép bước tiếp theo chạy.',
            }
        );

        const promptTa = document.createElement('textarea');
        promptTa.id = promptId;
        promptTa.className = 'wf-textarea';
        promptTa.rows = 3;
        promptTa.dataset.field = 'approval-prompt';
        promptTa.placeholder = 'Mô tả mục đích, URL đích và tác động cần phê duyệt...';
        promptTa.disabled = Boolean(readOnly);
        promptTa.value = String(
            draft.input.summary ??
            draft.config.prompt ??
            draft.input.prompt ??
            draft.input.reason ??
            ''
        );
        promptTa.addEventListener('focus', () => trackFocus(promptTa));
        promptTa.addEventListener('input', () => {
            const val = promptTa.value;
            draft.config.prompt = val;
            if ('reason' in properties && !('summary' in properties)) {
                draft.input.reason = val;
            } else {
                draft.input.summary = val;
            }
            emitChange();
        });

        promptField.appendChild(promptTa);
        if (promptHint) promptField.appendChild(promptHint);
        appSec.appendChild(promptField);

        const twoPersonWrap = document.createElement('label');
        twoPersonWrap.className = 'wf-checkbox-row';

        const twoPersonCb = document.createElement('input');
        twoPersonCb.type = 'checkbox';
        twoPersonCb.className = 'wf-checkbox';
        twoPersonCb.dataset.field = 'require-two-person';
        twoPersonCb.checked = Boolean(
            draft.config.require_two_person ?? draft.input.require_two_person ?? false
        );
        twoPersonCb.disabled = Boolean(readOnly);
        twoPersonCb.addEventListener('change', () => {
            const checked = Boolean(twoPersonCb.checked);
            draft.config.require_two_person = checked;
            if ('require_two_person' in properties || !capability?.input_schema) {
                draft.input.require_two_person = checked;
            }
            emitChange();
        });

        const twoPersonSpan = document.createElement('span');
        twoPersonSpan.className = 'wf-checkbox-label';
        twoPersonSpan.textContent = 'Yêu cầu phê duyệt 2 người (require_two_person)';

        twoPersonWrap.appendChild(twoPersonCb);
        twoPersonWrap.appendChild(twoPersonSpan);
        appSec.appendChild(twoPersonWrap);

        form.appendChild(appSec);

        handledKeys.add('summary');
        handledKeys.add('prompt');
        handledKeys.add('reason');
        handledKeys.add('require_two_person');
    }

    // Dynamic JSON Schema properties section
    const propEntries = Object.entries(properties).filter(([k]) => !handledKeys.has(k));
    if (propEntries.length > 0) {
        const paramsSec = document.createElement('section');
        paramsSec.className = 'wf-inspector-section';

        const secHead = document.createElement('div');
        secHead.className = 'wf-section-head';
        const secTitle = document.createElement('h4');
        secTitle.className = 'wf-section-title';
        secTitle.textContent = 'Tham số Node (Input Schema)';
        secHead.appendChild(secTitle);
        paramsSec.appendChild(secHead);

        for (const [key, propSchema] of propEntries) {
            const pSchema = propSchema && typeof propSchema === 'object' ? propSchema : {};
            const pType = resolvePrimaryJsonType(pSchema);
            const isRequired = requiredSet.has(key);
            const fieldId = `wf-field-${nodeId}-${key}`;
            const labelText = pSchema.title ? String(pSchema.title) : humanizeFieldKey(key);
            const currentVal =
                draft.input[key] !== undefined ? draft.input[key] : pSchema.default;

            if (pType === 'boolean') {
                const boolWrap = document.createElement('div');
                boolWrap.className = 'wf-field wf-field-boolean';

                const cbRow = document.createElement('label');
                cbRow.className = 'wf-checkbox-row';
                cbRow.setAttribute('for', fieldId);

                const cb = document.createElement('input');
                cb.id = fieldId;
                cb.type = 'checkbox';
                cb.className = 'wf-checkbox';
                cb.checked = Boolean(currentVal);
                cb.disabled = Boolean(readOnly);
                cb.addEventListener('change', () => {
                    draft.input[key] = Boolean(cb.checked);
                    emitChange();
                });

                const span = document.createElement('span');
                span.className = 'wf-checkbox-label';
                span.textContent = labelText;

                cbRow.appendChild(cb);
                cbRow.appendChild(span);
                boolWrap.appendChild(cbRow);

                if (pSchema.description) {
                    const hint = document.createElement('div');
                    hint.className = 'wf-field-hint';
                    hint.textContent = String(pSchema.description);
                    boolWrap.appendChild(hint);
                }

                paramsSec.appendChild(boolWrap);
                continue;
            }

            if (pType === 'integer' || pType === 'number') {
                const boundsParts = [];
                if (typeof pSchema.minimum === 'number') boundsParts.push(`min: ${pSchema.minimum}`);
                if (typeof pSchema.maximum === 'number') boundsParts.push(`max: ${pSchema.maximum}`);
                const combinedHint = [pSchema.description || '', boundsParts.join(' · ')]
                    .filter(Boolean)
                    .join(' — ');

                const { field, hintEl } = createFieldWrapper(labelText, {
                    required: isRequired,
                    htmlFor: fieldId,
                    hint: combinedHint,
                });

                const numInput = document.createElement('input');
                numInput.id = fieldId;
                numInput.type = 'number';
                numInput.className = 'wf-input';
                if (typeof pSchema.minimum === 'number') numInput.min = String(pSchema.minimum);
                if (typeof pSchema.maximum === 'number') numInput.max = String(pSchema.maximum);
                numInput.step = pType === 'integer' ? '1' : 'any';
                numInput.value =
                    currentVal !== undefined && currentVal !== null ? String(currentVal) : '';
                numInput.disabled = Boolean(readOnly);

                const errEl = document.createElement('div');
                errEl.className = 'wf-field-error';
                errEl.hidden = true;

                numInput.addEventListener('input', () => {
                    const raw = numInput.value.trim();
                    if (raw === '') {
                        delete draft.input[key];
                        errEl.hidden = true;
                        emitChange();
                        return;
                    }
                    const parsed = pType === 'integer' ? parseInt(raw, 10) : parseFloat(raw);
                    if (!Number.isFinite(parsed)) {
                        errEl.textContent = 'Giá trị số không hợp lệ.';
                        errEl.hidden = false;
                        return;
                    }
                    if (typeof pSchema.minimum === 'number' && parsed < pSchema.minimum) {
                        errEl.textContent = `Giá trị tối thiểu là ${pSchema.minimum}.`;
                        errEl.hidden = false;
                    } else if (typeof pSchema.maximum === 'number' && parsed > pSchema.maximum) {
                        errEl.textContent = `Giá trị tối đa là ${pSchema.maximum}.`;
                        errEl.hidden = false;
                    } else {
                        errEl.hidden = true;
                    }
                    draft.input[key] = parsed;
                    emitChange();
                });

                field.appendChild(numInput);
                field.appendChild(errEl);
                if (hintEl) field.appendChild(hintEl);
                paramsSec.appendChild(field);
                continue;
            }

            if (pType === 'array') {
                const isActionsField = key === 'actions' || key === 'action_steps';
                if (isActionsField) {
                    const { field, hintEl } = createFieldWrapper(labelText, {
                        required: isRequired,
                        hint:
                            pSchema.description ||
                            'Xây dựng chuỗi thao tác trình duyệt tuần tự (goto, click, fill, wait_for, extract_text, extract_table, screenshot).',
                    });

                    const builderEl = renderWebAeActionsBuilder({
                        fieldKey: key,
                        initialActions: Array.isArray(currentVal) ? currentVal : [],
                        readOnly,
                        onTrackFocus: trackFocus,
                        onUpdateActions: (nextActions) => {
                            draft.input[key] = nextActions;
                            emitChange();
                        },
                    });

                    field.appendChild(builderEl);
                    if (hintEl) field.appendChild(hintEl);
                    paramsSec.appendChild(field);
                    continue;
                }

                // General JSON array textarea with live validation
                const { field, hintEl } = createFieldWrapper(`${labelText} (JSON Array)`, {
                    required: isRequired,
                    htmlFor: fieldId,
                    hint: pSchema.description || 'Nhập mảng JSON hợp lệ, VD: ["item1", "item2"]',
                });

                const ta = document.createElement('textarea');
                ta.id = fieldId;
                ta.className = 'wf-textarea wf-json-input';
                ta.rows = 3;
                ta.disabled = Boolean(readOnly);
                ta.value =
                    currentVal !== undefined && currentVal !== null
                        ? JSON.stringify(currentVal, null, 2)
                        : '[]';

                const errEl = document.createElement('div');
                errEl.className = 'wf-field-error';
                errEl.hidden = true;

                ta.addEventListener('focus', () => trackFocus(ta));
                ta.addEventListener('input', () => {
                    const raw = ta.value.trim();
                    if (!raw) {
                        draft.input[key] = [];
                        errEl.hidden = true;
                        emitChange();
                        return;
                    }
                    try {
                        const parsed = JSON.parse(raw);
                        if (!Array.isArray(parsed)) {
                            errEl.textContent = 'Giá trị phải là một JSON Array ([...]).';
                            errEl.hidden = false;
                            return;
                        }
                        errEl.hidden = true;
                        draft.input[key] = parsed;
                        emitChange();
                    } catch (err) {
                        errEl.textContent = `Lỗi cú pháp JSON: ${err.message}`;
                        errEl.hidden = false;
                    }
                });

                field.appendChild(ta);
                field.appendChild(errEl);
                if (hintEl) field.appendChild(hintEl);
                paramsSec.appendChild(field);
                continue;
            }

            if (pType === 'object') {
                const { field, hintEl } = createFieldWrapper(`${labelText} (JSON Object)`, {
                    required: isRequired,
                    htmlFor: fieldId,
                    hint: pSchema.description || 'Nhập đối tượng JSON hợp lệ, VD: {"key": "value"}',
                });

                const ta = document.createElement('textarea');
                ta.id = fieldId;
                ta.className = 'wf-textarea wf-json-input';
                ta.rows = 4;
                ta.disabled = Boolean(readOnly);
                ta.value =
                    currentVal && typeof currentVal === 'object'
                        ? JSON.stringify(currentVal, null, 2)
                        : '{}';

                const errEl = document.createElement('div');
                errEl.className = 'wf-field-error';
                errEl.hidden = true;

                ta.addEventListener('focus', () => trackFocus(ta));
                ta.addEventListener('input', () => {
                    const raw = ta.value.trim();
                    if (!raw) {
                        draft.input[key] = {};
                        errEl.hidden = true;
                        emitChange();
                        return;
                    }
                    try {
                        const parsed = JSON.parse(raw);
                        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
                            errEl.textContent = 'Giá trị phải là một JSON Object ({...}).';
                            errEl.hidden = false;
                            return;
                        }
                        errEl.hidden = true;
                        draft.input[key] = parsed;
                        emitChange();
                    } catch (err) {
                        errEl.textContent = `Lỗi cú pháp JSON: ${err.message}`;
                        errEl.hidden = false;
                    }
                });

                field.appendChild(ta);
                field.appendChild(errEl);
                if (hintEl) field.appendChild(hintEl);
                paramsSec.appendChild(field);
                continue;
            }

            // String fields: enum -> <select>, format: "uri" -> URL input w/ LAN prefix hint, multiline -> <textarea>, else <input type="text">
            if (Array.isArray(pSchema.enum) && pSchema.enum.length > 0) {
                const { field, hintEl } = createFieldWrapper(labelText, {
                    required: isRequired,
                    htmlFor: fieldId,
                    hint: pSchema.description || '',
                });

                const sel = document.createElement('select');
                sel.id = fieldId;
                sel.className = 'wf-select';
                sel.disabled = Boolean(readOnly);

                if (!isRequired) {
                    const blank = document.createElement('option');
                    blank.value = '';
                    blank.textContent = '-- Chọn giá trị --';
                    sel.appendChild(blank);
                }

                const curStr = currentVal !== undefined && currentVal !== null ? String(currentVal) : '';
                for (const optVal of pSchema.enum) {
                    const opt = document.createElement('option');
                    opt.value = String(optVal);
                    opt.textContent = String(optVal);
                    if (String(optVal) === curStr) opt.selected = true;
                    sel.appendChild(opt);
                }

                sel.addEventListener('change', () => {
                    if (sel.value === '' && !isRequired) {
                        delete draft.input[key];
                    } else {
                        draft.input[key] = sel.value;
                    }
                    emitChange();
                });

                field.appendChild(sel);
                if (hintEl) field.appendChild(hintEl);
                paramsSec.appendChild(field);
                continue;
            }

            const isUri = pSchema.format === 'uri' || key === 'target_url' || key.endsWith('_url');
            const isMultiline =
                !isUri &&
                (pSchema.format === 'multiline' ||
                    (typeof pSchema.maxLength === 'number' && pSchema.maxLength >= 500) ||
                    MULTILINE_FIELD_KEYS.has(key));

            if (isMultiline) {
                const { field, hintEl } = createFieldWrapper(labelText, {
                    required: isRequired,
                    htmlFor: fieldId,
                    hint: pSchema.description || '',
                });

                const ta = document.createElement('textarea');
                ta.id = fieldId;
                ta.className = 'wf-textarea';
                ta.rows = 3;
                ta.value = currentVal !== undefined && currentVal !== null ? String(currentVal) : '';
                ta.placeholder = pSchema.default ? String(pSchema.default) : '';
                ta.disabled = Boolean(readOnly);
                ta.addEventListener('focus', () => trackFocus(ta));
                ta.addEventListener('input', () => {
                    draft.input[key] = ta.value;
                    emitChange();
                });

                field.appendChild(ta);
                if (hintEl) field.appendChild(hintEl);
                paramsSec.appendChild(field);
                continue;
            }

            const uriHint = isUri
                ? pSchema.description ||
                  'Chỉ chấp nhận URL thuộc danh sách tiền tố LAN được duyệt (vd: https://ae-dev.hospital.local/...) hoặc biến {{trigger.input.target_url}}.'
                : pSchema.description || '';

            const { field, hintEl } = createFieldWrapper(labelText, {
                required: isRequired,
                htmlFor: fieldId,
                hint: uriHint,
            });

            const input = document.createElement('input');
            input.id = fieldId;
            input.type = 'text';
            if (isUri) {
                input.setAttribute('inputmode', 'url');
                input.dataset.format = 'uri';
                input.placeholder = 'https://ae-dev.hospital.local/... hoặc {{trigger.input.target_url}}';
            } else if (pSchema.default !== undefined && pSchema.default !== null) {
                input.placeholder = String(pSchema.default);
            }
            input.className = isUri ? 'wf-input wf-url-input' : 'wf-input';
            input.value = currentVal !== undefined && currentVal !== null ? String(currentVal) : '';
            input.disabled = Boolean(readOnly);
            input.addEventListener('focus', () => trackFocus(input));
            input.addEventListener('input', () => {
                draft.input[key] = input.value;
                emitChange();
            });

            field.appendChild(input);
            if (hintEl) field.appendChild(hintEl);
            paramsSec.appendChild(field);
        }

        form.appendChild(paramsSec);
    }

    // Special client_action routing, URL prefix narrowing & retry_max security section
    if (nodeType === 'client_action') {
        const clientSec = document.createElement('section');
        clientSec.className = 'wf-inspector-section wf-client-routing-section';

        const cHead = document.createElement('div');
        cHead.className = 'wf-section-head';
        const cTitle = document.createElement('h4');
        cTitle.className = 'wf-section-title';
        cTitle.textContent = 'Định tuyến Client & Bảo mật thực thi';
        cHead.appendChild(cTitle);
        clientSec.appendChild(cHead);

        // target_client_id
        const tcId = `wf-target-client-${nodeId}`;
        const { field: tcField, hintEl: tcHint } = createFieldWrapper(
            'Target Client ID (tùy chọn)',
            {
                htmlFor: tcId,
                hint: 'Để trống để tự động chọn máy trạm Windows pb_runner đang online & được duyệt.',
            }
        );
        const tcInput = document.createElement('input');
        tcInput.id = tcId;
        tcInput.type = 'text';
        tcInput.className = 'wf-input wf-mono-input';
        tcInput.dataset.field = 'target_client_id';
        tcInput.placeholder = 'VD: cli_win_qa01';
        tcInput.value = String(draft.config.target_client_id ?? draft.target_client_id ?? '');
        tcInput.disabled = Boolean(readOnly);
        tcInput.addEventListener('focus', () => trackFocus(tcInput));
        tcInput.addEventListener('input', () => {
            const val = tcInput.value.trim();
            if (val) {
                draft.config.target_client_id = val;
            } else {
                delete draft.config.target_client_id;
            }
            emitChange();
        });
        tcField.appendChild(tcInput);
        if (tcHint) tcField.appendChild(tcHint);
        clientSec.appendChild(tcField);

        // required_tags
        const tagsId = `wf-required-tags-${nodeId}`;
        const { field: tagsField, hintEl: tagsHint } = createFieldWrapper(
            'Required Client Tags (tùy chọn)',
            {
                htmlFor: tagsId,
                hint: 'Phân tách bằng dấu phẩy (vd: windows, chrome, qa).',
            }
        );
        const tagsInput = document.createElement('input');
        tagsInput.id = tagsId;
        tagsInput.type = 'text';
        tagsInput.className = 'wf-input';
        tagsInput.dataset.field = 'required_tags';
        tagsInput.placeholder = 'windows, chrome';
        const existingTags = draft.config.required_tags ?? draft.required_tags ?? [];
        tagsInput.value = Array.isArray(existingTags) ? existingTags.join(', ') : String(existingTags || '');
        tagsInput.disabled = Boolean(readOnly);
        tagsInput.addEventListener('input', () => {
            const parsed = tagsInput.value
                .split(',')
                .map((s) => s.trim())
                .filter(Boolean);
            if (parsed.length > 0) {
                draft.config.required_tags = parsed;
            } else {
                delete draft.config.required_tags;
            }
            emitChange();
        });
        tagsField.appendChild(tagsInput);
        if (tagsHint) tagsField.appendChild(tagsHint);
        clientSec.appendChild(tagsField);

        // allowed_url_prefixes narrowing
        const prefId = `wf-url-prefixes-${nodeId}`;
        const { field: prefField, hintEl: prefHint } = createFieldWrapper(
            'Thu hẹp URL Allowlist (allowed_url_prefixes)',
            {
                htmlFor: prefId,
                hint: 'Mỗi dòng một tiền tố URL nội bộ (chỉ thu hẹp thêm, giao với allowlist của máy trạm — INV-WF-08).',
            }
        );
        const prefTa = document.createElement('textarea');
        prefTa.id = prefId;
        prefTa.className = 'wf-textarea wf-mono-input';
        prefTa.rows = 2;
        prefTa.dataset.field = 'allowed_url_prefixes';
        prefTa.placeholder = 'https://ae-dev.hospital.local/';
        const existingPrefixes = draft.config.allowed_url_prefixes ?? draft.allowed_url_prefixes ?? [];
        prefTa.value = Array.isArray(existingPrefixes)
            ? existingPrefixes.join('\n')
            : String(existingPrefixes || '');
        prefTa.disabled = Boolean(readOnly);
        prefTa.addEventListener('input', () => {
            const lines = prefTa.value
                .split(/\r?\n/)
                .map((s) => s.trim())
                .filter(Boolean);
            if (lines.length > 0) {
                draft.config.allowed_url_prefixes = lines;
            } else {
                delete draft.config.allowed_url_prefixes;
            }
            emitChange();
        });
        prefField.appendChild(prefTa);
        if (prefHint) prefField.appendChild(prefHint);
        clientSec.appendChild(prefField);

        // retry_max (locked to 0 for high-risk non-idempotent steps!)
        const lockRetry = riskLevel === 'high' && !isIdempotent;
        const retryId = `wf-retry-max-${nodeId}`;
        const retrySecurityTooltip =
            'Bị khóa bảo mật: Không tự động retry cho bước rủi ro cao (high-risk) không idempotent để tránh lặp hành động gây tác động.';
        const { field: retryField, hintEl: retryHint } = createFieldWrapper(
            'Số lần tự động thử lại (retry_max)',
            {
                htmlFor: retryId,
                hint: lockRetry
                    ? retrySecurityTooltip
                    : 'Số lần retry tối đa khi lỗi tạm thời (0–2; tương ứng max_attempts 1–3).',
            }
        );

        const retryInput = document.createElement('input');
        retryInput.id = retryId;
        retryInput.type = 'number';
        retryInput.className = 'wf-input';
        retryInput.dataset.field = 'retry_max';
        retryInput.min = '0';
        retryInput.max = '2';
        retryInput.step = '1';

        const currentRetry =
            draft.config.retry_max !== undefined
                ? Number(draft.config.retry_max)
                : draft.retry_max !== undefined
                    ? Number(draft.retry_max)
                    : draft.retry_policy?.max_attempts
                        ? Math.max(0, Number(draft.retry_policy.max_attempts) - 1)
                        : 0;

        retryInput.value = lockRetry ? '0' : String(Math.max(0, Math.min(2, Number.isFinite(currentRetry) ? currentRetry : 0)));
        retryInput.disabled = Boolean(readOnly || lockRetry);
        if (lockRetry) {
            retryInput.title = retrySecurityTooltip;
            retryField.title = retrySecurityTooltip;
            retryField.classList.add('wf-field-locked');
        }

        retryInput.addEventListener('input', () => {
            if (lockRetry) return;
            const parsed = Math.max(0, Math.min(2, parseInt(retryInput.value, 10) || 0));
            draft.config.retry_max = parsed;
            draft.retry_policy = {
                ...(draft.retry_policy && typeof draft.retry_policy === 'object' ? draft.retry_policy : {}),
                max_attempts: parsed + 1,
            };
            emitChange();
        });

        retryField.appendChild(retryInput);
        if (hintElOrWarn(hintElSafe(retryHint), lockRetry)) {
            retryField.appendChild(retryHint);
        }
        clientSec.appendChild(retryField);

        form.appendChild(clientSec);
    }

    root.appendChild(form);

    // 5. Live Step Execution Result Panel (when `stepRun` is provided)
    if (stepRun && typeof stepRun === 'object') {
        const runPanel = renderStepRunPanel({
            containerEl,
            stepRun,
            onLoadArtifactBlob,
        });
        root.appendChild(runPanel);
    }

    containerEl.appendChild(root);
}

function hintElSafe(el) {
    return el || null;
}

function hintElOrWarn(el, isSecurityLock) {
    if (!el) return false;
    if (isSecurityLock) {
        el.classList.add('wf-security-hint');
    }
    return true;
}

export default {
    renderNodeInspector,
    buildUpstreamExpressions,
    getBuiltInNodeSchema,
    sanitizeNodeRisk,
    cleanupInspectorObjectUrls,
    esc,
};
