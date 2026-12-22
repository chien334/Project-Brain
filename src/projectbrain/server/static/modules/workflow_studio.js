/**
 * ProjectBrain — Dynamic Workflow Studio (`/app/workflows`, Phase 3)
 *
 * Air-gap ES module (zero CDN dependencies, strict Fetch + ReadableStream SSE,
 * authenticated Blob URL artifact previews, zero query tokens, strict XSS escaping).
 *
 * Mounted in `#workflowStudioTab` (`/app/workflows`).
 * Integrates seamlessly with:
 * - `./workflow_canvas.js` (`createWorkflowCanvas`)
 * - `./workflow_inspector.js` (`renderNodeInspector`, `cleanupInspectorObjectUrls`)
 * - `./workflow_studio.css` (`.wf-*` layout & component primitives)
 * - Optional Phase 4 `./workflow_approvals.js` mount hook (`?view=approvals`)
 */

import { PBWorkbench } from './workbench_bridge.js';

const esc = (val) => PBWorkbench.escapeHTML(val);

const MODULE_QUERY = (() => {
    try {
        if (typeof import.meta !== 'undefined' && import.meta.url) {
            return new URL(import.meta.url).search || '';
        }
    } catch (_) {
        // Non-URL runtime environment
    }
    return '';
})();

const TAB_ID = 'workflowStudioTab';
const DESIGNER_PRESETS = new Set(['admin', 'pm', 'tech_lead', 'ba', 'qc']);
const RUNNER_PRESETS = new Set(['admin', 'pm', 'tech_lead', 'ba', 'qc']);
const CLIENT_MGR_PRESETS = new Set(['admin', 'pm']);
const APPROVER_PRESETS = new Set(['admin', 'pm']);

const TERMINAL_RUN_STATUSES = new Set(['done', 'failed', 'killed', 'cancelled']);
const ACTIVE_RUN_STATUSES = new Set(['queued', 'running', 'waiting_approval']);
const TERMINAL_SSE_EVENTS = new Set(['done', 'failed', 'killed', 'run_killed', 'cancelled']);
const MAX_SSE_RECONNECTS = 4;
const SSE_RECONNECT_BASE_MS = 1200;
const MAX_LOG_LINES_PER_STEP = 250;
const MAX_LIVE_LOG_DOM_LINES = 200;
const MAX_RUN_FEED_ITEMS = 120;
const ALLOWED_LOG_LEVELS = new Set(['info', 'warn', 'warning', 'error', 'debug', 'success']);

function sanitizeLogLevel(rawLevel, fallback = 'info') {
    const lower = String(rawLevel || '').trim().toLowerCase();
    return ALLOWED_LOG_LEVELS.has(lower) ? lower : fallback;
}

function logLevelCssClass(rawLevel) {
    const lvl = sanitizeLogLevel(rawLevel, 'info');
    return lvl === 'warn' ? 'warning' : lvl;
}

const RUN_STATUS_META = {
    queued: { label: 'Chờ chạy', riskTone: 'low' },
    running: { label: 'Đang chạy', riskTone: 'medium' },
    waiting_approval: { label: 'Chờ phê duyệt', riskTone: 'medium' },
    done: { label: 'Hoàn tất', riskTone: 'low' },
    failed: { label: 'Thất bại', riskTone: 'high' },
    killed: { label: 'Đã dừng khẩn cấp', riskTone: 'high' },
    cancelled: { label: 'Đã hủy', riskTone: 'low' },
};

const STEP_STATUS_META = {
    pending: { label: 'Chờ', riskTone: 'low' },
    waiting_approval: { label: 'Chờ duyệt', riskTone: 'medium' },
    leased: { label: 'Đã giao runner', riskTone: 'medium' },
    running: { label: 'Đang chạy', riskTone: 'medium' },
    done: { label: 'Hoàn tất', riskTone: 'low' },
    failed: { label: 'Lỗi', riskTone: 'high' },
    killed: { label: 'Đã dừng', riskTone: 'high' },
    cancelled: { label: 'Đã hủy', riskTone: 'low' },
    skipped: { label: 'Bỏ qua', riskTone: 'low' },
};

const SYNTHETIC_CONTROL_CAPABILITIES = [
    {
        capability_id: 'trigger.manual',
        version: '1.0.0',
        title: 'Trigger (Bắt đầu)',
        display_name: 'Trigger (Bắt đầu)',
        description: 'Điểm khởi phát quy trình thủ công hoặc qua MCP / API.',
        category: 'trigger',
        node_type: 'trigger',
        risk_level: 'low',
        risk_badge: 'low',
        requires_approval: false,
        builtin: true,
        source: 'builtin',
        availability: 'online',
        status_badge: 'online',
        input_schema: { type: 'object', properties: {} },
    },
    {
        capability_id: 'sink.done',
        version: '1.0.0',
        title: 'Sink (Kết thúc)',
        display_name: 'Sink (Kết thúc)',
        description: 'Điểm kết thúc luồng và gom kết quả tóm tắt.',
        category: 'trigger',
        node_type: 'sink',
        risk_level: 'low',
        risk_badge: 'low',
        requires_approval: false,
        builtin: true,
        source: 'builtin',
        availability: 'online',
        status_badge: 'online',
        input_schema: { type: 'object', properties: {} },
    },
];

// ---------------------------------------------------------------------------
// Relative ESM Dependency Loader (propagates ?v= cache-buster cleanly)
// ---------------------------------------------------------------------------

const studioDeps = {
    createWorkflowCanvas: null,
    renderNodeInspector: null,
    cleanupInspectorObjectUrls: null,
    approvalsModule: null,
    unmountApprovalsView: null,
};

let studioDepsPromise = null;
let approvalsModulePromise = null;
let externalApprovalsMountFn = null;

async function ensureStudioDeps() {
    if (!studioDepsPromise) {
        studioDepsPromise = Promise.all([
            import(`./workflow_canvas.js${MODULE_QUERY}`).catch((err) => {
                console.warn('[WorkflowStudio] Could not load ./workflow_canvas.js:', err);
                return null;
            }),
            import(`./workflow_inspector.js${MODULE_QUERY}`).catch((err) => {
                console.warn('[WorkflowStudio] Could not load ./workflow_inspector.js:', err);
                return null;
            }),
        ]).then(([canvasMod, inspectorMod]) => {
            studioDeps.createWorkflowCanvas =
                canvasMod?.createWorkflowCanvas
                || canvasMod?.default?.createWorkflowCanvas
                || (typeof canvasMod?.default === 'function' ? canvasMod.default : null);
            studioDeps.renderNodeInspector =
                inspectorMod?.renderNodeInspector
                || inspectorMod?.default?.renderNodeInspector
                || (typeof inspectorMod?.default === 'function' ? inspectorMod.default : null);
            studioDeps.cleanupInspectorObjectUrls =
                inspectorMod?.cleanupInspectorObjectUrls
                || inspectorMod?.default?.cleanupInspectorObjectUrls
                || null;
            return studioDeps;
        });
    }
    return studioDepsPromise;
}

async function loadPhase4ApprovalsModule() {
    if (studioDeps.approvalsModule) {
        return studioDeps.approvalsModule;
    }
    if (!approvalsModulePromise) {
        approvalsModulePromise = import(`./workflow_approvals.js${MODULE_QUERY}`)
            .then((mod) => {
                studioDeps.approvalsModule = mod || null;
                const unmountFn = mod?.unmountApprovalsView || mod?.default?.unmountApprovalsView || null;
                studioDeps.unmountApprovalsView = typeof unmountFn === 'function' ? unmountFn : null;
                return studioDeps.approvalsModule;
            })
            .catch(() => {
                approvalsModulePromise = null;
                studioDeps.approvalsModule = null;
                studioDeps.unmountApprovalsView = null;
                return null;
            });
    }
    return approvalsModulePromise;
}

export function registerApprovalsMountHook(mountFn) {
    externalApprovalsMountFn = typeof mountFn === 'function' ? mountFn : null;
}

// ---------------------------------------------------------------------------
// Module Runtime State
// ---------------------------------------------------------------------------

let hostTabEl = null;
let rootEl = null;
let mounted = false;
let subscribersBound = false;
let canvasInstance = null;
let inspectorCleanup = null;
let approvalsCleanup = null;
let approvalsMountToken = 0;
let approvalsMountedByPhase4 = false;

const activeBlobUrls = new Set();
const artifactBlobCache = new Map(); // `${projectId}:${artifactId}` -> { blob, blobUrl, contentType, size }

const state = {
    projectId: 'default',
    activeView: 'canvas', // 'canvas' | 'runs' | 'clients' | 'templates' | 'approvals'
    saving: false,

    // Capabilities & Templates
    capabilities: [],
    templates: [],
    paletteSearch: '',
    paletteLoading: false,

    // Workflows & Immutable Versions
    workflows: [],
    selectedWorkflowId: '',
    currentWorkflow: null,
    versions: [],
    viewingVersionNum: null,
    showVersionDiff: false,
    dag: createStarterDag(),
    dirty: false,
    selectedNodeId: null,
    selectedEdgeKey: null,

    // Live Run Monitor & SSE
    runs: [],
    runsLoading: false,
    runsFilterStatus: 'all',
    runsFilterWorkflowOnly: false,
    activeRun: null,
    stepStatuses: {},
    stepDetailsByNode: {},
    runFeed: [],
    sseConnected: false,
    sseGeneration: 0,
    sseAbortController: null,
    sseReconnectTimer: null,
    sseLastEventId: 0,

    // Clients & Approvals
    clients: [],
    clientsLoading: false,
    approvals: [],
    approvalsLoading: false,
    pendingApprovalCount: 0,
};

// ---------------------------------------------------------------------------
// Helpers: Starter DAG, RBAC Permissions, Normalization & Formatting
// ---------------------------------------------------------------------------

function createStarterDag() {
    return {
        nodes: [
            {
                node_id: 'start',
                node_type: 'trigger',
                label: 'Manual / MCP Trigger',
                x: 80,
                y: 150,
                position: { x: 80, y: 150 },
                input: {},
            },
            {
                node_id: 'finish',
                node_type: 'sink',
                label: 'Hoàn tất (Done)',
                x: 420,
                y: 150,
                position: { x: 420, y: 150 },
                input: {},
            },
        ],
        edges: [{ from: 'start', to: 'finish' }],
    };
}

function deepClone(obj) {
    if (obj === null || obj === undefined) return obj;
    try {
        return JSON.parse(JSON.stringify(obj));
    } catch (_) {
        return obj;
    }
}

function getEffectivePreset(account) {
    if (!account) return '';
    const preset = String(account.role_preset || '').trim().toLowerCase();
    if (preset) return preset;
    const active = String(account.active_persona || '').trim().toLowerCase();
    if (active) return active;
    return String(account.primary_persona || '').trim().toLowerCase();
}

function resolvePermissions() {
    const account = typeof PBWorkbench.getAccount === 'function' ? PBWorkbench.getAccount() : null;
    if (!account) {
        return {
            account: null,
            isPortalOnly: false,
            isAdmin: false,
            canDesign: false,
            canRun: false,
            canManageClients: false,
            canApprove: false,
            canKill: false,
            readOnly: true,
        };
    }

    const role = String(account.role || 'reader').trim().toLowerCase();
    const caps = Array.isArray(account.capabilities)
        ? account.capabilities.map((c) => String(c || '').trim())
        : [];
    const preset = getEffectivePreset(account);
    const isAdmin = role === 'admin' || caps.includes('*');
    const isPortalOnly = !isAdmin && (
        (typeof PBWorkbench.isPortalOnly === 'function' && PBWorkbench.isPortalOnly())
        || caps.includes('portal:only')
        || preset === 'client'
    );

    if (isPortalOnly) {
        return {
            account,
            isPortalOnly: true,
            isAdmin: false,
            canDesign: false,
            canRun: false,
            canManageClients: false,
            canApprove: false,
            canKill: false,
            readOnly: true,
        };
    }

    const hasCap = (cap) => {
        if (isAdmin) return true;
        if (typeof PBWorkbench.hasCapability === 'function' && PBWorkbench.hasCapability(cap)) {
            return true;
        }
        return caps.includes(cap);
    };

    const isCollab = role === 'admin' || role === 'collaborator' || role === 'owner' || role === 'editor';
    const canDesign = isAdmin || (isCollab && (hasCap('workflow:design') || (caps.length === 0 && DESIGNER_PRESETS.has(preset))));
    const canRun = isAdmin || (isCollab && (hasCap('workflow:run') || (caps.length === 0 && RUNNER_PRESETS.has(preset))));
    const canManageClients = isAdmin || (isCollab && (hasCap('workflow:manage_clients') || (caps.length === 0 && CLIENT_MGR_PRESETS.has(preset))));
    const canApprove = isAdmin || (isCollab && (hasCap('workflow:approve_high_risk') || (caps.length === 0 && APPROVER_PRESETS.has(preset))));
    const canKill = canRun || canManageClients;

    return {
        account,
        isPortalOnly: false,
        isAdmin,
        canDesign,
        canRun,
        canManageClients,
        canApprove,
        canKill,
        readOnly: !canDesign,
    };
}

function formatEpoch(ts) {
    if (!ts) return '—';
    const num = Number(ts);
    if (!Number.isFinite(num) || num <= 0) return '—';
    const ms = num > 1e12 ? num : num * 1000;
    try {
        return new Date(ms).toLocaleString('vi-VN', {
            hour12: false,
            year: 'numeric',
            month: '2-digit',
            day: '2-digit',
            hour: '2-digit',
            minute: '2-digit',
            second: '2-digit',
        });
    } catch (_) {
        return String(ts);
    }
}

function formatDuration(startedAt, finishedAt) {
    const start = Number(startedAt || 0);
    if (!start) return '—';
    const end = Number(finishedAt || Math.floor(Date.now() / 1000));
    const sec = Math.max(0, Math.round(end - start));
    if (sec < 60) return `${sec}s`;
    const mins = Math.floor(sec / 60);
    return `${mins}m ${sec % 60}s`;
}

function formatBytes(bytes) {
    const num = Number(bytes || 0);
    if (!Number.isFinite(num) || num <= 0) return '0 B';
    if (num < 1024) return `${num} B`;
    if (num < 1024 * 1024) return `${(num / 1024).toFixed(1)} KB`;
    return `${(num / (1024 * 1024)).toFixed(2)} MB`;
}

function normalizeNodeId(node) {
    return String(node?.node_id ?? node?.id ?? '');
}

function normalizeNodeType(node) {
    return String(node?.node_type ?? node?.type ?? 'server_action');
}

function normalizeEdge(edge) {
    const from = String(edge?.from ?? edge?.source ?? '');
    const to = String(edge?.to ?? edge?.target ?? '');
    const out = { from, to };
    const pickNonEmpty = (v) => (v !== undefined && v !== null && String(v).trim() !== '' ? String(v).trim() : null);
    const condBranch = pickNonEmpty(edge?.condition_branch);
    const cond = pickNonEmpty(edge?.condition);
    const branch = pickNonEmpty(edge?.branch);
    const caseVal = pickNonEmpty(edge?.case);
    const label = pickNonEmpty(edge?.label);
    const resolved = condBranch ?? cond ?? branch ?? caseVal ?? label;
    if (resolved !== null) {
        out.condition_branch = condBranch ?? resolved;
        out.condition = cond ?? resolved;
        if (branch !== null) out.branch = branch;
        if (label !== null && condBranch === null && cond === null && branch === null && caseVal === null) {
            out.label = label;
        }
    }
    return out;
}

function normalizeDagForCanvas(rawDag) {
    const dag = rawDag && typeof rawDag === 'object' ? deepClone(rawDag) : { nodes: [], edges: [] };
    const rawNodes = Array.isArray(dag.nodes) ? dag.nodes : [];
    const rawEdges = Array.isArray(dag.edges) ? dag.edges : [];

    const nodes = rawNodes.map((n, idx) => {
        const nid = normalizeNodeId(n) || `step_${idx + 1}`;
        const ntype = normalizeNodeType(n);
        const posX = Number.isFinite(Number(n?.x))
            ? Number(n.x)
            : (Number.isFinite(Number(n?.position?.x)) ? Number(n.position.x) : 80 + (idx % 4) * 240);
        const posY = Number.isFinite(Number(n?.y))
            ? Number(n.y)
            : (Number.isFinite(Number(n?.position?.y)) ? Number(n.position.y) : 100 + Math.floor(idx / 4) * 150);

        return {
            ...n,
            node_id: nid,
            id: nid,
            node_type: ntype,
            type: ntype,
            label: String(n?.label || n?.title || n?.capability_id || nid),
            x: posX,
            y: posY,
            position: { x: posX, y: posY },
            input: (n?.input && typeof n.input === 'object' && !Array.isArray(n.input)) ? n.input : {},
        };
    });

    const edges = rawEdges
        .map(normalizeEdge)
        .filter((e) => e.from && e.to);

    return {
        ...dag,
        nodes,
        edges,
    };
}

function sanitizeDagForApi(rawDag) {
    const normalized = normalizeDagForCanvas(rawDag);
    const nodes = normalized.nodes.map((n) => {
        const clean = {
            node_id: normalizeNodeId(n),
            node_type: normalizeNodeType(n),
            label: String(n.label || normalizeNodeId(n)),
            position: {
                x: Math.round(Number(n.x ?? n.position?.x ?? 80)),
                y: Math.round(Number(n.y ?? n.position?.y ?? 100)),
            },
        };
        if (n.capability_id) clean.capability_id = String(n.capability_id);
        if (n.input && typeof n.input === 'object' && Object.keys(n.input).length > 0) {
            clean.input = deepClone(n.input);
        }
        if (n.config && typeof n.config === 'object' && Object.keys(n.config).length > 0) {
            clean.config = deepClone(n.config);
        }
        if (n.target_client_id) clean.target_client_id = String(n.target_client_id);
        if (Array.isArray(n.required_tags) && n.required_tags.length > 0) {
            clean.required_tags = n.required_tags.map((t) => String(t).trim()).filter(Boolean);
        }
        if (Array.isArray(n.allowed_url_prefixes) && n.allowed_url_prefixes.length > 0) {
            clean.allowed_url_prefixes = n.allowed_url_prefixes.map((u) => String(u).trim()).filter(Boolean);
        }
        if (typeof n.requires_approval === 'boolean') {
            clean.requires_approval = n.requires_approval;
        }
        if (Number.isFinite(Number(n.timeout_sec)) && Number(n.timeout_sec) > 0) {
            clean.timeout_sec = Math.round(Number(n.timeout_sec));
        }
        return clean;
    });

    const edges = normalized.edges.map((e) => {
        const clean = { from: e.from, to: e.to };
        const condBranch = e.condition_branch ?? e.condition ?? e.branch ?? e.label ?? null;
        if (condBranch) {
            clean.condition_branch = String(condBranch);
            clean.condition = String(e.condition || condBranch);
        }
        if (e.branch) clean.branch = String(e.branch);
        else if (!condBranch && e.label) clean.label = String(e.label);
        return clean;
    });

    const result = { nodes, edges };
    if (normalized.metadata && typeof normalized.metadata === 'object') {
        result.metadata = deepClone(normalized.metadata);
    }
    return result;
}

function computeUpstreamNodes(dag, targetNodeId) {
    if (!dag || !targetNodeId) return [];
    const nodesById = new Map();
    for (const n of dag.nodes || []) {
        nodesById.set(normalizeNodeId(n), n);
    }
    const incoming = new Map();
    for (const e of dag.edges || []) {
        const src = String(e.from ?? e.source ?? '');
        const dst = String(e.to ?? e.target ?? '');
        if (!src || !dst) continue;
        if (!incoming.has(dst)) incoming.set(dst, []);
        incoming.get(dst).push(src);
    }

    const visited = new Set();
    const queue = [...(incoming.get(targetNodeId) || [])];
    const upstream = [];
    while (queue.length > 0) {
        const curr = queue.shift();
        if (!curr || curr === targetNodeId || visited.has(curr)) continue;
        visited.add(curr);
        const nodeObj = nodesById.get(curr);
        if (nodeObj) upstream.push(nodeObj);
        for (const prev of incoming.get(curr) || []) {
            if (!visited.has(prev)) queue.push(prev);
        }
    }
    return upstream;
}

function findCapabilityForNode(node) {
    if (!node) return null;
    const capId = String(node.capability_id || '').trim();
    const allCaps = [...SYNTHETIC_CONTROL_CAPABILITIES, ...(state.capabilities || [])];
    if (capId) {
        const exact = allCaps.find((c) => c.capability_id === capId);
        if (exact) return exact;
    }
    const ntype = normalizeNodeType(node);
    return allCaps.find((c) => c.node_type === ntype) || null;
}

function generateUniqueNodeId(base) {
    const cleanBase = String(base || 'step')
        .toLowerCase()
        .replace(/[^a-z0-9_]+/g, '_')
        .replace(/^_+|_+$/g, '')
        .slice(0, 32) || 'step';
    const existing = new Set((state.dag?.nodes || []).map((n) => normalizeNodeId(n)));
    if (!existing.has(cleanBase)) return cleanBase;
    let i = 2;
    while (existing.has(`${cleanBase}_${i}`)) i += 1;
    return `${cleanBase}_${i}`;
}

function buildDefaultInputFromSchema(schema) {
    const out = {};
    const props = schema && typeof schema === 'object' ? schema.properties : null;
    if (!props || typeof props !== 'object') return out;
    for (const [key, prop] of Object.entries(props)) {
        if (prop && typeof prop === 'object' && prop.default !== undefined) {
            out[key] = deepClone(prop.default);
        }
    }
    return out;
}

function createNodeFromCapability(cap, position = null) {
    const capId = String(cap?.capability_id || '');
    const ntype = String(cap?.node_type || (cap?.source === 'client' ? 'client_action' : 'server_action'));
    const shortBase = capId ? capId.split('.').slice(-1)[0] : ntype;
    const nodeId = generateUniqueNodeId(shortBase);
    const existingCount = (state.dag?.nodes || []).length;
    const x = Number.isFinite(Number(position?.x))
        ? Math.round(Number(position.x))
        : 120 + (existingCount % 4) * 230;
    const y = Number.isFinite(Number(position?.y))
        ? Math.round(Number(position.y))
        : 120 + Math.floor(existingCount / 4) * 140;

    const node = {
        node_id: nodeId,
        id: nodeId,
        node_type: ntype,
        type: ntype,
        label: String(cap?.display_name || cap?.title || capId || nodeId),
        x,
        y,
        position: { x, y },
        input: buildDefaultInputFromSchema(cap?.input_schema),
        risk_level: cap?.risk_level || cap?.risk_badge || 'low',
    };
    if (capId && !capId.startsWith('trigger.') && !capId.startsWith('sink.')) {
        node.capability_id = capId;
    }
    if (cap?.requires_approval || cap?.risk_level === 'high') {
        node.requires_approval = true;
    }
    return node;
}

function computeDagDiff(olderDag, latestDag) {
    const oldNodes = new Map((olderDag?.nodes || []).map((n) => [normalizeNodeId(n), n]));
    const newNodes = new Map((latestDag?.nodes || []).map((n) => [normalizeNodeId(n), n]));
    const addedNodes = [];
    const removedNodes = [];
    const modifiedNodes = [];

    for (const [id, n] of newNodes.entries()) {
        if (!oldNodes.has(id)) {
            addedNodes.push(id);
        } else {
            const prev = oldNodes.get(id);
            const prevSig = JSON.stringify({
                t: normalizeNodeType(prev),
                c: prev.capability_id || '',
                l: prev.label || '',
                i: prev.input || {},
            });
            const nextSig = JSON.stringify({
                t: normalizeNodeType(n),
                c: n.capability_id || '',
                l: n.label || '',
                i: n.input || {},
            });
            if (prevSig !== nextSig) modifiedNodes.push(id);
        }
    }
    for (const id of oldNodes.keys()) {
        if (!newNodes.has(id)) removedNodes.push(id);
    }

    const edgeKey = (e) => {
        const branchVal = e.condition_branch ?? e.condition ?? e.branch ?? e.label ?? '';
        return `${e.from ?? e.source}->${e.to ?? e.target}${branchVal ? `[${branchVal}]` : ''}`;
    };
    const oldEdges = new Set((olderDag?.edges || []).map(edgeKey));
    const newEdges = new Set((latestDag?.edges || []).map(edgeKey));
    const addedEdges = [...newEdges].filter((k) => !oldEdges.has(k));
    const removedEdges = [...oldEdges].filter((k) => !newEdges.has(k));

    return { addedNodes, removedNodes, modifiedNodes, addedEdges, removedEdges };
}

async function copyTextSafe(text, containerEl = null) {
    const str = String(text ?? '');
    if (typeof PBWorkbench.copyText === 'function') {
        return PBWorkbench.copyText(str, containerEl);
    }
    if (typeof window !== 'undefined' && window.PBWorkbench && typeof window.PBWorkbench.copyText === 'function') {
        return window.PBWorkbench.copyText(str, containerEl);
    }
    return false;
}

// ---------------------------------------------------------------------------
// Authenticated Artifact Blob Preview (INV-WF-12: zero token in URL)
// ---------------------------------------------------------------------------

function revokeAllArtifactBlobs() {
    for (const url of activeBlobUrls) {
        try {
            URL.revokeObjectURL(url);
        } catch (_) {
            // Already revoked
        }
    }
    activeBlobUrls.clear();
    artifactBlobCache.clear();

    const formSlot = rootEl?.querySelector('#wfsInspectorFormSlot');
    if (formSlot && typeof studioDeps.cleanupInspectorObjectUrls === 'function') {
        try {
            studioDeps.cleanupInspectorObjectUrls(formSlot);
        } catch (_) {
            // noop
        }
    }
}

async function fetchArtifactBlobRecord(artifactId, projectId = state.projectId) {
    const cleanId = String(artifactId || '').trim();
    const cleanProj = String(projectId || state.projectId || 'default').trim();
    if (!cleanId) throw new Error('Thiếu mã artifact.');

    const cacheKey = `${cleanProj}:${cleanId}`;
    if (artifactBlobCache.has(cacheKey)) {
        return artifactBlobCache.get(cacheKey);
    }

    const url = `/workflows/artifacts/${encodeURIComponent(cleanId)}?project_id=${encodeURIComponent(cleanProj)}`;
    const res = await PBWorkbench.apiFetch(url, { method: 'GET' });
    if (!res.ok) {
        const msg = await PBWorkbench.extractApiError(res, `Không thể tải artifact (${res.status})`);
        throw new Error(msg);
    }

    const blob = await res.blob();
    const contentType = res.headers.get('Content-Type') || blob.type || 'application/octet-stream';
    const blobUrl = URL.createObjectURL(blob);
    activeBlobUrls.add(blobUrl);

    const record = {
        artifactId: cleanId,
        blob,
        blobUrl,
        contentType,
        size: blob.size,
    };
    artifactBlobCache.set(cacheKey, record);
    return record;
}

async function downloadArtifactSafe(artifact) {
    const artifactId = artifact?.artifact_id || artifact?.id;
    const filename = String(artifact?.filename || artifact?.name || `${artifactId || 'artifact'}.bin`);
    try {
        const rec = await fetchArtifactBlobRecord(artifactId, state.projectId);
        const link = document.createElement('a');
        link.href = rec.blobUrl;
        link.download = filename;
        link.rel = 'noopener';
        document.body.appendChild(link);
        link.click();
        link.remove();
    } catch (err) {
        PBWorkbench.showToast(err?.message || 'Không thể tải xuống artifact.', 'error');
    }
}

// ---------------------------------------------------------------------------
// Live Run Monitor via fetch() + ReadableStream SSE (INV-WF-12)
// ---------------------------------------------------------------------------

function stopRunSseStream() {
    state.sseGeneration += 1;
    state.sseConnected = false;
    if (state.sseReconnectTimer) {
        clearTimeout(state.sseReconnectTimer);
        state.sseReconnectTimer = null;
    }
    if (state.sseAbortController) {
        try {
            state.sseAbortController.abort();
        } catch (_) {
            // noop
        }
        state.sseAbortController = null;
    }
}

function appendRunFeed(level, message, meta = {}) {
    state.runFeed.unshift({
        ts: Math.floor(Date.now() / 1000),
        level: String(level || 'info'),
        message: String(message || ''),
        nodeId: meta.nodeId ? String(meta.nodeId) : '',
    });
    if (state.runFeed.length > MAX_RUN_FEED_ITEMS) {
        state.runFeed.length = MAX_RUN_FEED_ITEMS;
    }
}

function applyStepStatusesToCanvas() {
    if (canvasInstance && typeof canvasInstance.setStepStatuses === 'function') {
        canvasInstance.setStepStatuses({ ...state.stepStatuses });
    }
}

function seedRunSnapshot(runObj, stepsArr = []) {
    state.activeRun = runObj ? deepClone(runObj) : null;
    state.stepStatuses = {};
    state.stepDetailsByNode = {};
    const steps = Array.isArray(stepsArr) && stepsArr.length > 0
        ? stepsArr
        : (Array.isArray(runObj?.steps) ? runObj.steps : []);

    for (const step of steps) {
        const nid = String(step?.node_id || '');
        if (!nid) continue;
        state.stepStatuses[nid] = String(step.status || 'pending');
        state.stepDetailsByNode[nid] = deepClone(step);
    }
    applyStepStatusesToCanvas();
}

function handleRunSseFrame(eventName, payload, eventId) {
    if (eventId) {
        const parsedId = Number(eventId);
        if (Number.isFinite(parsedId) && parsedId > state.sseLastEventId) {
            state.sseLastEventId = parsedId;
        }
    }

    const evt = String(eventName || 'message').trim().toLowerCase();
    const data = payload && typeof payload === 'object' ? payload : {};

    if (!state.activeRun) {
        state.activeRun = {
            run_id: data.run_id || '',
            status: data.status || 'running',
            version_num: data.version_num || 1,
        };
    }

    if (evt === 'run_queued' || evt === 'run_started') {
        state.activeRun.status = evt === 'run_queued' ? 'queued' : 'running';
        appendRunFeed('info', evt === 'run_queued' ? 'Phiên chạy đã vào hàng đợi.' : 'Phiên chạy đã bắt đầu thực thi.');
        updateLiveRunBannerDom();
        return false;
    }

    if (evt === 'step_update') {
        const nid = String(data.node_id || '');
        if (nid) {
            const nextStatus = String(data.status || 'running');
            state.stepStatuses[nid] = nextStatus;
            const prev = state.stepDetailsByNode[nid] || {
                step_run_id: data.step_run_id || '',
                node_id: nid,
                node_type: data.node_type || '',
                logs_tail: [],
                artifacts: [],
            };
            state.stepDetailsByNode[nid] = {
                ...prev,
                ...data,
                logs_tail: Array.isArray(data.logs_tail) ? data.logs_tail : (prev.logs_tail || []),
                artifacts: Array.isArray(data.artifacts) ? data.artifacts : (prev.artifacts || []),
            };
            if (nextStatus === 'waiting_approval') {
                state.activeRun.status = 'waiting_approval';
            } else if (state.activeRun.status === 'queued' && (nextStatus === 'running' || nextStatus === 'leased')) {
                state.activeRun.status = 'running';
            }
            appendRunFeed(
                nextStatus === 'failed' || nextStatus === 'killed' ? 'error' : 'info',
                `Bước [${nid}] → ${STEP_STATUS_META[nextStatus]?.label || nextStatus}`,
                { nodeId: nid }
            );
            applyStepStatusesToCanvas();
            if (state.selectedNodeId === nid) {
                renderInspectorArea();
            }
        }
        updateLiveRunBannerDom();
        return false;
    }

    if (evt === 'step_log') {
        const nid = String(data.node_id || '');
        if (nid) {
            const incomingStepRunId = String(data.step_run_id || '');
            if (!state.stepDetailsByNode[nid]) {
                state.stepDetailsByNode[nid] = {
                    step_run_id: incomingStepRunId,
                    node_id: nid,
                    status: state.stepStatuses[nid] || 'running',
                    logs_tail: [],
                    artifacts: [],
                };
            } else if (incomingStepRunId && !state.stepDetailsByNode[nid].step_run_id) {
                state.stepDetailsByNode[nid].step_run_id = incomingStepRunId;
            }
            const currentStepRunId = String(state.stepDetailsByNode[nid].step_run_id || '');
            if (incomingStepRunId && currentStepRunId && incomingStepRunId !== currentStepRunId) {
                return false;
            }
            const logs = state.stepDetailsByNode[nid].logs_tail || [];
            const logEntry = {
                ts: data.ts || Math.floor(Date.now() / 1000),
                level: sanitizeLogLevel(data.level, 'info'),
                message: String(data.message || ''),
            };
            logs.push(logEntry);
            if (logs.length > MAX_LOG_LINES_PER_STEP) {
                logs.splice(0, logs.length - MAX_LOG_LINES_PER_STEP);
            }
            state.stepDetailsByNode[nid].logs_tail = logs;
            if (state.selectedNodeId === nid) {
                const patched = appendInspectorStepLogDom(nid, incomingStepRunId, logEntry, logs.length);
                if (!patched) {
                    renderInspectorArea();
                }
            }
        }
        return false;
    }

    if (evt === 'artifact_uploaded') {
        const nid = String(data.node_id || '');
        if (nid) {
            if (!state.stepDetailsByNode[nid]) {
                state.stepDetailsByNode[nid] = {
                    step_run_id: data.step_run_id || '',
                    node_id: nid,
                    status: state.stepStatuses[nid] || 'running',
                    logs_tail: [],
                    artifacts: [],
                };
            }
            const artifacts = state.stepDetailsByNode[nid].artifacts || [];
            const artifactObj = data.artifact || data;
            const aid = artifactObj.artifact_id || artifactObj.id;
            if (aid && !artifacts.some((a) => (a.artifact_id || a.id) === aid)) {
                artifacts.push(artifactObj);
            }
            state.stepDetailsByNode[nid].artifacts = artifacts;
            appendRunFeed('info', `Bước [${nid}] đã tải lên artifact: ${artifactObj.filename || aid}`, { nodeId: nid });
            if (state.selectedNodeId === nid) {
                renderInspectorArea();
            }
        }
        return false;
    }

    if (evt === 'approval_required') {
        state.activeRun.status = 'waiting_approval';
        state.activeRun.pending_approval = {
            approval_id: data.approval_id,
            step_run_id: data.step_run_id,
            node_id: data.node_id,
            capability_id: data.capability_id,
            risk_level: data.risk_level || 'high',
        };
        if (data.node_id) {
            state.stepStatuses[data.node_id] = 'waiting_approval';
            applyStepStatusesToCanvas();
        }
        appendRunFeed('warning', `Cần phê duyệt (High Risk) cho bước [${data.node_id || data.capability_id || 'approval'}].`, {
            nodeId: data.node_id,
        });
        loadApprovals().catch(() => {});
        updateLiveRunBannerDom();
        return false;
    }

    if (evt === 'approval_decided') {
        if (state.activeRun?.pending_approval?.approval_id === data.approval_id) {
            state.activeRun.pending_approval = null;
        }
        if (data.status === 'approved') {
            state.activeRun.status = 'running';
            appendRunFeed('success', `Yêu cầu phê duyệt ${data.approval_id} đã được chấp thuận.`);
        } else {
            appendRunFeed('warning', `Yêu cầu phê duyệt ${data.approval_id}: ${data.status || 'rejected'}.`);
        }
        loadApprovals().catch(() => {});
        updateLiveRunBannerDom();
        return false;
    }

    if (TERMINAL_SSE_EVENTS.has(evt)) {
        const finalStatus = evt === 'run_killed' ? 'killed' : evt;
        state.activeRun.status = finalStatus;
        if (data.error_code) state.activeRun.error_code = data.error_code;
        if (data.error_detail) state.activeRun.error_detail = data.error_detail;
        if (data.output_summary !== undefined) state.activeRun.output_summary = data.output_summary;
        if (data.finished_at) state.activeRun.finished_at = data.finished_at;
        state.sseConnected = false;

        appendRunFeed(
            finalStatus === 'done' ? 'success' : 'error',
            `Phiên chạy kết thúc: ${RUN_STATUS_META[finalStatus]?.label || finalStatus}${data.error_detail ? ` — ${data.error_detail}` : ''}`
        );
        updateLiveRunBannerDom();

        if (state.activeRun.run_id) {
            refreshRunDetail(state.activeRun.run_id).catch(() => {});
            loadRuns().catch(() => {});
        }
        return true;
    }

    return false;
}

async function consumeRunSseStream(runId, generation, attempt = 0) {
    if (generation !== state.sseGeneration) return;

    const controller = new AbortController();
    state.sseAbortController = controller;

    const headers = {
        Accept: 'text/event-stream',
        ...(state.sseLastEventId > 0 ? { 'Last-Event-ID': String(state.sseLastEventId) } : {}),
    };

    const url = `/workflows/runs/${encodeURIComponent(runId)}/stream`;
    let sawTerminal = false;

    try {
        // Strict INV-WF-12: authenticated Fetch + ReadableStream SSE via Authorization/cookie headers only
        const res = await PBWorkbench.apiFetch(url, {
            method: 'GET',
            headers,
            signal: controller.signal,
            silentAuth: false,
        });

        if (generation !== state.sseGeneration) return;

        if (!res.ok) {
            const errMsg = await PBWorkbench.extractApiError(res, `SSE kết nối thất bại (${res.status})`);
            if ([400, 401, 403, 404].includes(res.status)) {
                state.sseConnected = false;
                appendRunFeed('error', `Luồng SSE bị từ chối (${res.status}): ${errMsg}`);
                PBWorkbench.showToast(errMsg, 'error');
                updateLiveRunBannerDom();
                return;
            }
            throw new Error(errMsg);
        }

        if (!res.body || typeof res.body.getReader !== 'function') {
            throw new Error('Trình duyệt không hỗ trợ ReadableStream SSE.');
        }

        state.sseConnected = true;
        updateLiveRunBannerDom();

        const reader = res.body.getReader();
        const decoder = new TextDecoder('utf-8');
        let buffer = '';
        let currentEvent = 'message';
        let currentId = '';
        let dataLines = [];

        const flushFrame = () => {
            if (dataLines.length === 0) {
                currentEvent = 'message';
                currentId = '';
                return false;
            }
            const rawData = dataLines.join('\n');
            const evtName = currentEvent || 'message';
            const evtId = currentId;
            dataLines = [];
            currentEvent = 'message';
            currentId = '';

            let parsed = null;
            try {
                parsed = JSON.parse(rawData);
            } catch (_) {
                parsed = { message: rawData };
            }
            return handleRunSseFrame(evtName, parsed, evtId);
        };

        const processLine = (rawLine) => {
            const line = rawLine.endsWith('\r') ? rawLine.slice(0, -1) : rawLine;
            if (line === '') return flushFrame();
            if (line.startsWith(':')) return false; // keepalive comment
            const colonIdx = line.indexOf(':');
            const field = colonIdx === -1 ? line : line.slice(0, colonIdx);
            let value = colonIdx === -1 ? '' : line.slice(colonIdx + 1);
            if (value.startsWith(' ')) value = value.slice(1);

            if (field === 'event') currentEvent = value.trim() || 'message';
            else if (field === 'id' && !value.includes('\0')) currentId = value.trim();
            else if (field === 'data') dataLines.push(value);
            return false;
        };

        while (true) {
            const { value, done } = await reader.read();
            if (generation !== state.sseGeneration) {
                try { await reader.cancel(); } catch (_) { /* noop */ }
                return;
            }
            if (done) break;

            buffer += decoder.decode(value, { stream: true });
            let nlIdx = buffer.indexOf('\n');
            while (nlIdx !== -1) {
                const rawLine = buffer.slice(0, nlIdx);
                buffer = buffer.slice(nlIdx + 1);
                if (processLine(rawLine)) {
                    sawTerminal = true;
                    try { await reader.cancel(); } catch (_) { /* noop */ }
                    return;
                }
                nlIdx = buffer.indexOf('\n');
            }
        }

        buffer += decoder.decode();
        if (buffer.length > 0) {
            for (const rawLine of buffer.split('\n')) {
                if (processLine(rawLine)) {
                    sawTerminal = true;
                    return;
                }
            }
        }
        if (flushFrame()) {
            sawTerminal = true;
            return;
        }
    } catch (err) {
        if (controller.signal.aborted || generation !== state.sseGeneration) return;
        state.sseConnected = false;
        appendRunFeed('warning', `Mất kết nối luồng SSE (${err?.message || 'network'}).`);
        updateLiveRunBannerDom();
    }

    if (
        sawTerminal
        || generation !== state.sseGeneration
        || TERMINAL_RUN_STATUSES.has(state.activeRun?.status)
    ) {
        state.sseConnected = false;
        updateLiveRunBannerDom();
        return;
    }

    if (attempt < MAX_SSE_RECONNECTS) {
        const delayMs = SSE_RECONNECT_BASE_MS * Math.pow(2, attempt);
        state.sseReconnectTimer = setTimeout(() => {
            state.sseReconnectTimer = null;
            consumeRunSseStream(runId, generation, attempt + 1);
        }, delayMs);
    } else {
        state.sseConnected = false;
        appendRunFeed('warning', 'Hết số lần thử kết nối lại SSE. Tải snapshot cuối cùng từ server.');
        refreshRunDetail(runId).catch(() => {});
        updateLiveRunBannerDom();
    }
}

async function attachRunMonitor(runId, { switchToCanvas = true } = {}) {
    if (!runId) return;
    stopRunSseStream();
    revokeAllArtifactBlobs();
    state.sseLastEventId = 0;
    state.runFeed = [];

    const detail = await refreshRunDetail(runId);
    if (!detail) return;

    if (detail.workflow_id && detail.workflow_id !== state.selectedWorkflowId) {
        await selectWorkflow(detail.workflow_id, { keepRun: true, silentRender: true });
    }

    if (switchToCanvas && state.activeView !== 'canvas') {
        state.activeView = 'canvas';
    }
    render();

    if (ACTIVE_RUN_STATUSES.has(detail.status)) {
        const gen = state.sseGeneration;
        consumeRunSseStream(runId, gen, 0);
    }
}

function clearRunMonitor() {
    stopRunSseStream();
    revokeAllArtifactBlobs();
    state.activeRun = null;
    state.stepStatuses = {};
    state.stepDetailsByNode = {};
    state.runFeed = [];
    applyStepStatusesToCanvas();
    updateLiveRunBannerDom();
    renderInspectorArea();
}

// ---------------------------------------------------------------------------
// REST API Calls (strictly matching routes/workflows.py)
// ---------------------------------------------------------------------------

async function loadCapabilities() {
    state.paletteLoading = true;
    try {
        const data = await PBWorkbench.apiJson(
            `/workflows/capabilities?project_id=${encodeURIComponent(state.projectId)}`
        );
        state.capabilities = Array.isArray(data?.capabilities) ? data.capabilities : [];
        state.templates = Array.isArray(data?.templates) ? data.templates : [];
    } catch (err) {
        state.capabilities = [];
        if (err?.status !== 403) {
            PBWorkbench.showToast(err?.message || 'Không thể tải danh sách năng lực workflow.', 'error');
        }
    } finally {
        state.paletteLoading = false;
    }
}

async function loadWorkflows({ preserveSelection = true } = {}) {
    try {
        const data = await PBWorkbench.apiJson(
            `/workflows?project_id=${encodeURIComponent(state.projectId)}&include_templates=true`
        );
        state.workflows = Array.isArray(data?.workflows) ? data.workflows : [];

        if (preserveSelection && state.selectedWorkflowId) {
            const exists = state.workflows.some((w) => w.workflow_id === state.selectedWorkflowId);
            if (exists) {
                await selectWorkflow(state.selectedWorkflowId, { keepRun: true, silentRender: true });
                return;
            }
        }

        if (state.workflows.length > 0 && !state.dirty) {
            await selectWorkflow(state.workflows[0].workflow_id, { keepRun: false, silentRender: true });
        } else if (state.workflows.length === 0 && !state.selectedWorkflowId) {
            state.currentWorkflow = null;
            state.versions = [];
            state.viewingVersionNum = null;
            state.dag = createStarterDag();
        }
    } catch (err) {
        state.workflows = [];
        if (err?.status !== 403) {
            PBWorkbench.showToast(err?.message || 'Không thể tải danh sách quy trình.', 'error');
        }
    }
}

async function selectWorkflow(workflowId, { keepRun = false, silentRender = false } = {}) {
    if (!workflowId) {
        startNewWorkflowDraft();
        return;
    }
    if (!keepRun) {
        stopRunSseStream();
        revokeAllArtifactBlobs();
        state.activeRun = null;
        state.stepStatuses = {};
        state.stepDetailsByNode = {};
        state.runFeed = [];
    }
    try {
        const [wf, verData] = await Promise.all([
            PBWorkbench.apiJson(
                `/workflows/${encodeURIComponent(workflowId)}?project_id=${encodeURIComponent(state.projectId)}`
            ),
            PBWorkbench.apiJson(
                `/workflows/${encodeURIComponent(workflowId)}/versions?project_id=${encodeURIComponent(state.projectId)}`
            ).catch(() => ({ versions: [] })),
        ]);
        state.selectedWorkflowId = wf.workflow_id;
        state.currentWorkflow = wf;
        state.versions = Array.isArray(verData?.versions) ? verData.versions : [];
        state.viewingVersionNum = Number(wf.active_version || wf.latest_version || 1);
        state.showVersionDiff = false;
        state.dag = normalizeDagForCanvas(wf.dag || wf.version?.dag || createStarterDag());
        state.dirty = false;
        state.selectedNodeId = null;
        state.selectedEdgeKey = null;

        if (!silentRender) {
            render();
        }
    } catch (err) {
        PBWorkbench.showToast(err?.message || 'Không thể tải chi tiết quy trình.', 'error');
    }
}

function startNewWorkflowDraft() {
    stopRunSseStream();
    revokeAllArtifactBlobs();
    state.selectedWorkflowId = '';
    state.currentWorkflow = null;
    state.versions = [];
    state.viewingVersionNum = null;
    state.showVersionDiff = false;
    state.dag = createStarterDag();
    state.dirty = true;
    state.selectedNodeId = null;
    state.selectedEdgeKey = null;
    state.activeRun = null;
    state.stepStatuses = {};
    state.stepDetailsByNode = {};
    state.runFeed = [];
    state.activeView = 'canvas';
    render();
    PBWorkbench.showToast('Đã khởi tạo bản nháp quy trình mới.', 'info');
}

function selectWorkflowVersion(versionNum) {
    const targetNum = Number(versionNum);
    const match = state.versions.find((v) => Number(v.version_num ?? v.version) === targetNum);
    if (!match) return;
    state.viewingVersionNum = targetNum;
    state.dag = normalizeDagForCanvas(match.dag || createStarterDag());
    state.dirty = false;
    state.selectedNodeId = null;
    render();
}

async function republishSelectedVersion() {
    if (!state.currentWorkflow || !state.viewingVersionNum) return;
    const latestNum = Number(state.currentWorkflow.latest_version || 1);
    const targetVer = state.versions.find(
        (v) => Number(v.version_num ?? v.version) === Number(state.viewingVersionNum)
    );
    if (!targetVer) return;

    const ok = await PBWorkbench.confirmAction({
        title: `Khôi phục phiên bản v${state.viewingVersionNum}?`,
        message: `Hệ thống sẽ xuất bản phiên bản mới v${latestNum + 1} từ nội dung v${state.viewingVersionNum} (bảo toàn lịch sử bất biến).`,
        confirmLabel: 'Khôi phục (Republish)',
        cancelLabel: 'Hủy',
    });
    if (!ok) return;

    state.saving = true;
    try {
        const cleanDag = sanitizeDagForApi(targetVer.dag || state.dag);
        const updated = await PBWorkbench.apiJson(
            `/workflows/${encodeURIComponent(state.currentWorkflow.workflow_id)}`,
            {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    project_id: state.projectId,
                    dag: cleanDag,
                    name: state.currentWorkflow.name,
                    description: state.currentWorkflow.description || '',
                    change_note: `Khôi phục phiên bản từ v${state.viewingVersionNum}`,
                }),
            }
        );
        PBWorkbench.showToast(`Đã khôi phục thành phiên bản mới v${updated.latest_version || latestNum + 1}.`, 'success');
        await loadWorkflows({ preserveSelection: true });
        render();
    } catch (err) {
        PBWorkbench.showToast(err?.message || 'Khôi phục phiên bản thất bại.', 'error');
    } finally {
        state.saving = false;
    }
}

async function saveWorkflowVersion({ name, description, changeNote, isTemplate }) {
    const cleanName = String(name || '').trim();
    if (!cleanName) {
        PBWorkbench.showToast('Vui lòng nhập tên quy trình.', 'warning');
        return false;
    }

    const latestDag = canvasGetDag() || state.dag;
    const cleanDag = sanitizeDagForApi(latestDag);
    if (!Array.isArray(cleanDag.nodes) || cleanDag.nodes.length === 0) {
        PBWorkbench.showToast('DAG cần ít nhất 1 node trước khi lưu.', 'warning');
        return false;
    }

    state.saving = true;
    try {
        let saved = null;
        if (state.selectedWorkflowId && state.currentWorkflow) {
            saved = await PBWorkbench.apiJson(
                `/workflows/${encodeURIComponent(state.selectedWorkflowId)}`,
                {
                    method: 'PUT',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        project_id: state.projectId,
                        dag: cleanDag,
                        name: cleanName,
                        description: String(description || ''),
                        change_note: String(changeNote || 'Cập nhật phiên bản mới'),
                        status: 'active',
                    }),
                }
            );
            PBWorkbench.showToast(`Đã lưu phiên bản v${saved.latest_version || ''}.`, 'success');
        } else {
            saved = await PBWorkbench.apiJson('/workflows', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    project_id: state.projectId,
                    name: cleanName,
                    description: String(description || ''),
                    dag: cleanDag,
                    is_template: Boolean(isTemplate),
                    status: 'active',
                    change_note: String(changeNote || 'Phiên bản đầu tiên'),
                }),
            });
            state.selectedWorkflowId = saved.workflow_id;
            PBWorkbench.showToast(`Đã tạo quy trình "${saved.name}" (v${saved.latest_version || 1}).`, 'success');
        }
        state.dirty = false;
        await loadWorkflows({ preserveSelection: true });
        render();
        return true;
    } catch (err) {
        PBWorkbench.showToast(err?.message || 'Lưu phiên bản thất bại.', 'error');
        return false;
    } finally {
        state.saving = false;
    }
}

async function triggerWorkflowRun(triggerInputObj = {}) {
    if (!state.selectedWorkflowId) {
        PBWorkbench.showToast('Vui lòng lưu quy trình trước khi chạy.', 'warning');
        return false;
    }
    try {
        const body = {
            project_id: state.projectId,
            trigger_input: triggerInputObj && typeof triggerInputObj === 'object' ? triggerInputObj : {},
            trigger_type: 'manual',
        };
        if (state.viewingVersionNum) {
            body.version = Number(state.viewingVersionNum);
        }
        const runSummary = await PBWorkbench.apiJson(
            `/workflows/${encodeURIComponent(state.selectedWorkflowId)}/runs`,
            {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(body),
            }
        );
        PBWorkbench.showToast(`Đã kích hoạt phiên chạy ${runSummary.run_id}.`, 'success');
        stopRunSseStream();
        revokeAllArtifactBlobs();
        state.sseLastEventId = 0;
        state.runFeed = [];
        seedRunSnapshot(runSummary, runSummary.steps || []);
        updateLiveRunBannerDom();
        const gen = state.sseGeneration;
        consumeRunSseStream(runSummary.run_id, gen, 0);
        loadRuns().catch(() => {});
        return true;
    } catch (err) {
        PBWorkbench.showToast(err?.message || 'Không thể chạy quy trình.', 'error');
        return false;
    }
}

async function killWorkflowRun(runId) {
    if (!runId) return;
    const ok = await PBWorkbench.confirmAction({
        title: 'Dừng khẩn cấp phiên chạy (Kill Run)?',
        message: `Hệ thống sẽ thu hồi toàn bộ task lease đang chạy của ${runId} trong < 2 giây và dừng các client runner ngay lập tức.`,
        confirmLabel: 'Dừng khẩn cấp (Kill)',
        cancelLabel: 'Quay lại',
        danger: true,
    });
    if (!ok) return;

    try {
        await PBWorkbench.apiJson(`/workflows/runs/${encodeURIComponent(runId)}/kill`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ reason: 'killed_by_operator' }),
        });
        PBWorkbench.showToast(`Đã gửi lệnh Kill Run cho ${runId}.`, 'warning');
        await refreshRunDetail(runId);
        await loadRuns();
        render();
    } catch (err) {
        PBWorkbench.showToast(err?.message || 'Không thể dừng phiên chạy.', 'error');
    }
}

async function loadRuns() {
    state.runsLoading = true;
    try {
        const params = new URLSearchParams({
            project_id: state.projectId,
            limit: '50',
        });
        if (state.runsFilterWorkflowOnly && state.selectedWorkflowId) {
            params.set('workflow_id', state.selectedWorkflowId);
        }
        if (state.runsFilterStatus && state.runsFilterStatus !== 'all') {
            params.set('status', state.runsFilterStatus);
        }
        const data = await PBWorkbench.apiJson(`/workflows/runs?${params.toString()}`);
        state.runs = Array.isArray(data?.runs) ? data.runs : [];
    } catch (err) {
        state.runs = [];
        if (err?.status !== 403) {
            PBWorkbench.showToast(err?.message || 'Không thể tải lịch sử chạy.', 'error');
        }
    } finally {
        state.runsLoading = false;
    }
}

async function refreshRunDetail(runId) {
    if (!runId) return null;
    try {
        const data = await PBWorkbench.apiJson(`/workflows/runs/${encodeURIComponent(runId)}`);
        const runObj = data?.run || data;
        const steps = Array.isArray(data?.steps) ? data.steps : (runObj?.steps || []);
        if (runObj) {
            seedRunSnapshot(runObj, steps);
            updateLiveRunBannerDom();
            if (state.selectedNodeId) renderInspectorArea();
        }
        return runObj;
    } catch (err) {
        PBWorkbench.showToast(err?.message || 'Không thể tải chi tiết phiên chạy.', 'error');
        return null;
    }
}

async function loadClients() {
    state.clientsLoading = true;
    try {
        const data = await PBWorkbench.apiJson(
            `/workflows/clients?project_id=${encodeURIComponent(state.projectId)}&include_capabilities=true`
        );
        state.clients = Array.isArray(data?.clients) ? data.clients : [];
    } catch (err) {
        state.clients = [];
        if (err?.status !== 403) {
            PBWorkbench.showToast(err?.message || 'Không thể tải danh sách Client Runners.', 'error');
        }
    } finally {
        state.clientsLoading = false;
    }
}

async function mintEnrollmentToken(ttlSec = 900) {
    try {
        const res = await PBWorkbench.apiJson('/workflows/clients/enrollment-tokens', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                project_id: state.projectId,
                ttl_sec: Number(ttlSec) || 900,
            }),
        });
        PBWorkbench.showToast('Đã tạo mã đăng ký 1 lần (pb_enr_*). Hãy sao chép ngay!', 'success');
        return res;
    } catch (err) {
        PBWorkbench.showToast(err?.message || 'Không thể tạo mã đăng ký.', 'error');
        return null;
    }
}

async function approveClientRunner(clientId, allowedProjects, allowedUrlPrefixes) {
    try {
        await PBWorkbench.apiJson(`/workflows/clients/${encodeURIComponent(clientId)}/approve`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                allowed_projects: allowedProjects,
                allowed_url_prefixes: allowedUrlPrefixes,
            }),
        });
        PBWorkbench.showToast(`Đã phê duyệt Client Runner "${clientId}".`, 'success');
        await Promise.allSettled([loadClients(), loadCapabilities()]);
        render();
        return true;
    } catch (err) {
        PBWorkbench.showToast(err?.message || 'Phê duyệt client thất bại.', 'error');
        return false;
    }
}

async function patchClientPolicy(clientId, allowedProjects, allowedUrlPrefixes) {
    try {
        await PBWorkbench.apiJson(`/workflows/clients/${encodeURIComponent(clientId)}/policy`, {
            method: 'PATCH',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                allowed_projects: allowedProjects,
                allowed_url_prefixes: allowedUrlPrefixes,
            }),
        });
        PBWorkbench.showToast(`Đã cập nhật chính sách cho "${clientId}".`, 'success');
        await Promise.allSettled([loadClients(), loadCapabilities()]);
        render();
        return true;
    } catch (err) {
        PBWorkbench.showToast(err?.message || 'Cập nhật chính sách thất bại.', 'error');
        return false;
    }
}

async function revokeClientRunner(clientId) {
    const ok = await PBWorkbench.confirmAction({
        title: `Thu hồi khẩn cấp Client "${clientId}"?`,
        message: 'Kill Switch sẽ ngắt kết nối WebSocket, vô hiệu hóa token pb_cli_* và hủy toàn bộ lease của máy này trong < 2 giây.',
        confirmLabel: 'Thu hồi ngay (Kill Switch)',
        cancelLabel: 'Hủy',
        danger: true,
    });
    if (!ok) return;

    try {
        await PBWorkbench.apiJson(`/workflows/clients/${encodeURIComponent(clientId)}/revoke`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ reason: 'revoked_by_studio_operator' }),
        });
        PBWorkbench.showToast(`Đã thu hồi Client Runner "${clientId}".`, 'warning');
        await Promise.allSettled([loadClients(), loadCapabilities()]);
        render();
    } catch (err) {
        PBWorkbench.showToast(err?.message || 'Thu hồi client thất bại.', 'error');
    }
}

async function cloneBuiltinTemplate(templateId) {
    try {
        const wf = await PBWorkbench.apiJson(
            `/workflows/templates/${encodeURIComponent(templateId)}/clone`,
            {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ project_id: state.projectId }),
            }
        );
        PBWorkbench.showToast(`Đã nhân bản mẫu thành "${wf.name}".`, 'success');
        state.selectedWorkflowId = wf.workflow_id;
        state.activeView = 'canvas';
        await loadWorkflows({ preserveSelection: true });
        render();
    } catch (err) {
        PBWorkbench.showToast(err?.message || 'Nhân bản mẫu thất bại.', 'error');
    }
}

async function cloneProjectTemplateWorkflow(sourceWorkflowId) {
    try {
        const src = await PBWorkbench.apiJson(
            `/workflows/${encodeURIComponent(sourceWorkflowId)}?project_id=${encodeURIComponent(state.projectId)}`
        );
        const created = await PBWorkbench.apiJson('/workflows', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                project_id: state.projectId,
                name: `${src.name} (Bản sao)`,
                description: src.description || '',
                dag: sanitizeDagForApi(src.dag || src.version?.dag || createStarterDag()),
                is_template: false,
                status: 'active',
                change_note: `Nhân bản từ mẫu ${src.workflow_id}`,
            }),
        });
        PBWorkbench.showToast(`Đã nhân bản thành "${created.name}".`, 'success');
        state.selectedWorkflowId = created.workflow_id;
        state.activeView = 'canvas';
        await loadWorkflows({ preserveSelection: true });
        render();
    } catch (err) {
        PBWorkbench.showToast(err?.message || 'Nhân bản quy trình thất bại.', 'error');
    }
}

async function approvalsApiJson(url, options = {}) {
    const res = await PBWorkbench.apiFetch(url, {
        ...options,
        credentials: 'same-origin',
    });
    if (!res.ok) {
        let payload = null;
        try {
            const cloned = typeof res?.clone === 'function' ? res.clone() : res;
            payload = await cloned.json();
        } catch (_) {
            payload = null;
        }
        const structured = payload && typeof payload.detail === 'object' && !Array.isArray(payload.detail)
            ? payload.detail
            : null;
        const message = (structured && (structured.message || structured.error))
            || (typeof payload?.detail === 'string' ? payload.detail : '')
            || (typeof payload?.message === 'string' ? payload.message : '')
            || await PBWorkbench.extractApiError(res, `HTTP ${res.status}`);
        const err = new Error(String(message));
        err.status = res.status;
        err.code = structured?.error ? String(structured.error) : '';
        err.response = res;
        throw err;
    }
    if (res.status === 204) return null;
    return res.json();
}

function setPendingApprovalCount(rawCount, { dispatchEvent = true } = {}) {
    const parsed = Number(rawCount);
    const nextCount = Number.isFinite(parsed) && parsed > 0 ? Math.floor(parsed) : 0;
    state.pendingApprovalCount = nextCount;
    updateApprovalsBadgeDom();
    if (dispatchEvent && typeof window !== 'undefined') {
        window.dispatchEvent(new CustomEvent('pb:wf-approvals-count', {
            detail: { projectId: state.projectId, count: nextCount },
        }));
    }
}

async function loadApprovals() {
    state.approvalsLoading = true;
    try {
        const data = await approvalsApiJson(
            `/workflows/approvals?project_id=${encodeURIComponent(state.projectId)}&limit=100`
        );
        state.approvals = Array.isArray(data?.approvals) ? data.approvals : [];
        const pendingCount = Number.isFinite(Number(data?.pending_count))
            ? Number(data.pending_count)
            : state.approvals.filter((a) => a.status === 'pending').length;
        setPendingApprovalCount(pendingCount, { dispatchEvent: true });
    } catch (_) {
        state.approvals = [];
        setPendingApprovalCount(0, { dispatchEvent: true });
    } finally {
        state.approvalsLoading = false;
    }
}

async function decideApproval(approvalId, decision, comment = '') {
    const cleanDecision = String(decision || '').trim().toLowerCase();
    const cleanComment = String(comment || '').trim();
    if (cleanDecision === 'rejected' && !cleanComment) {
        PBWorkbench.showToast('Vui lòng nhập lý do khi từ chối phê duyệt.', 'warning');
        return false;
    }

    try {
        await approvalsApiJson(`/workflows/approvals/${encodeURIComponent(approvalId)}/decide`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                decision: cleanDecision,
                comment: cleanComment,
            }),
        });
        PBWorkbench.showToast(
            cleanDecision === 'approved' ? 'Đã phê duyệt bước High-Risk.' : 'Đã từ chối bước High-Risk.',
            cleanDecision === 'approved' ? 'success' : 'warning'
        );
        await loadApprovals();
        if (state.activeRun?.run_id) {
            await refreshRunDetail(state.activeRun.run_id);
        }
        render();
        return true;
    } catch (err) {
        PBWorkbench.showToast(err?.message || 'Không thể xử lý phê duyệt.', 'error');
        return false;
    }
}

// ---------------------------------------------------------------------------
// Canvas Integration (`workflow_canvas.js`)
// ---------------------------------------------------------------------------

function canvasGetDag() {
    if (canvasInstance && typeof canvasInstance.getDag === 'function') {
        const d = canvasInstance.getDag();
        if (d && Array.isArray(d.nodes)) return d;
    }
    return state.dag;
}

function canvasAddNode(node) {
    state.dag.nodes = [...(state.dag.nodes || []), node];
    state.dirty = true;
    state.selectedNodeId = normalizeNodeId(node);

    if (canvasInstance && typeof canvasInstance.addNode === 'function') {
        canvasInstance.addNode(node);
        if (typeof canvasInstance.selectNode === 'function') {
            canvasInstance.selectNode(state.selectedNodeId);
        }
    } else if (canvasInstance && typeof canvasInstance.setDag === 'function') {
        canvasInstance.setDag(state.dag);
    } else {
        renderCanvasFallback();
    }
    updateDirtyBadgeDom();
    renderInspectorArea();
}

function canvasUpdateNode(nodeId, updatedNode) {
    const idx = (state.dag.nodes || []).findIndex((n) => normalizeNodeId(n) === nodeId);
    if (idx === -1) return;
    const merged = {
        ...state.dag.nodes[idx],
        ...updatedNode,
        node_id: nodeId,
        id: nodeId,
    };
    state.dag.nodes[idx] = merged;
    state.dirty = true;

    if (canvasInstance && typeof canvasInstance.updateNode === 'function') {
        canvasInstance.updateNode(nodeId, merged);
    } else if (canvasInstance && typeof canvasInstance.setDag === 'function') {
        canvasInstance.setDag(state.dag);
    } else {
        renderCanvasFallback();
    }
    updateDirtyBadgeDom();
}

function canvasDeleteNode(nodeId) {
    state.dag.nodes = (state.dag.nodes || []).filter((n) => normalizeNodeId(n) !== nodeId);
    state.dag.edges = (state.dag.edges || []).filter((e) => e.from !== nodeId && e.to !== nodeId);
    state.dirty = true;
    if (state.selectedNodeId === nodeId) {
        state.selectedNodeId = null;
    }

    if (canvasInstance && typeof canvasInstance.setDag === 'function') {
        canvasInstance.setDag(deepClone(state.dag));
        applyStepStatusesToCanvas();
    } else {
        renderCanvasFallback();
    }
    updateDirtyBadgeDom();
    renderInspectorArea();
}

function destroyCanvasInstance() {
    if (canvasInstance && typeof canvasInstance.destroy === 'function') {
        try {
            canvasInstance.destroy();
        } catch (_) {
            // noop
        }
    }
    canvasInstance = null;
}

function destroyInspectorCleanup() {
    const formSlot = rootEl?.querySelector('#wfsInspectorFormSlot');
    if (formSlot && typeof studioDeps.cleanupInspectorObjectUrls === 'function') {
        try {
            studioDeps.cleanupInspectorObjectUrls(formSlot);
        } catch (_) {
            // noop
        }
    }
    if (typeof inspectorCleanup === 'function') {
        try {
            inspectorCleanup();
        } catch (_) {
            // noop
        }
    }
    inspectorCleanup = null;
}

function destroyApprovalsCleanup() {
    approvalsMountToken += 1;
    if (typeof approvalsCleanup === 'function') {
        try {
            approvalsCleanup();
        } catch (_) {
            // noop
        }
    }
    approvalsCleanup = null;
    if (approvalsMountedByPhase4 && typeof studioDeps.unmountApprovalsView === 'function') {
        try {
            studioDeps.unmountApprovalsView();
        } catch (_) {
            // noop
        }
    }
    approvalsMountedByPhase4 = false;
}

function resolveCapabilityFromPayload(payload) {
    if (!payload) return null;
    const all = [...SYNTHETIC_CONTROL_CAPABILITIES, ...(state.capabilities || [])];
    if (typeof payload === 'object' && payload.capability_id) {
        return all.find((c) => c.capability_id === payload.capability_id) || payload;
    }
    const id = typeof payload === 'string' ? payload : String(payload.capability_id || '');
    return all.find((c) => c.capability_id === id) || (typeof payload === 'object' ? payload : null);
}

function mountCanvasIntoDom() {
    destroyCanvasInstance();
    const host = rootEl?.querySelector('#wfsCanvasHost');
    if (!host) return;
    host.textContent = '';

    const perms = resolvePermissions();
    const effectiveReadOnly = perms.readOnly || isViewingOlderVersion();

    if (typeof studioDeps.createWorkflowCanvas === 'function') {
        canvasInstance = studioDeps.createWorkflowCanvas(host, {
            onSelectNode: (nodeId) => {
                state.selectedNodeId = nodeId ? String(nodeId) : null;
                state.selectedEdgeKey = null;
                renderInspectorArea();
            },
            onSelectEdge: (edgeKey) => {
                state.selectedEdgeKey = edgeKey || null;
            },
            onChange: (nextDag) => {
                if (effectiveReadOnly) {
                    if (canvasInstance && typeof canvasInstance.setDag === 'function') {
                        canvasInstance.setDag(deepClone(state.dag));
                    }
                    return;
                }
                if (!nextDag || !Array.isArray(nextDag.nodes)) return;
                state.dag = normalizeDagForCanvas(nextDag);
                state.dirty = true;
                updateDirtyBadgeDom();
                if (state.selectedNodeId) {
                    const stillExists = state.dag.nodes.some((n) => normalizeNodeId(n) === state.selectedNodeId);
                    if (!stillExists) {
                        state.selectedNodeId = null;
                        renderInspectorArea();
                    }
                }
            },
            onDropCapability: (capPayload, coords) => {
                if (effectiveReadOnly) return;
                const cap = resolveCapabilityFromPayload(capPayload);
                if (!cap) return;
                canvasAddNode(createNodeFromCapability(cap, coords));
                PBWorkbench.showToast(`Đã thêm bước "${cap.display_name || cap.title || cap.capability_id}".`, 'info', 2000);
            },
        });

        if (canvasInstance && typeof canvasInstance.setDag === 'function') {
            canvasInstance.setDag(deepClone(state.dag));
        }
        applyStepStatusesToCanvas();
        if (state.selectedNodeId && typeof canvasInstance?.selectNode === 'function') {
            canvasInstance.selectNode(state.selectedNodeId);
        }
    } else {
        renderCanvasFallback();
        bindFallbackDropTarget(host, effectiveReadOnly);
    }
}

function bindFallbackDropTarget(host, readOnly) {
    if (!host || host.dataset.wfsFallbackDrop === '1') return;
    host.dataset.wfsFallbackDrop = '1';

    host.addEventListener('dragover', (e) => {
        if (readOnly) return;
        e.preventDefault();
        if (e.dataTransfer) e.dataTransfer.dropEffect = 'copy';
        host.classList.add('is-drop-target');
    });

    host.addEventListener('dragleave', () => {
        host.classList.remove('is-drop-target');
    });

    host.addEventListener('drop', (e) => {
        host.classList.remove('is-drop-target');
        if (readOnly) return;
        e.preventDefault();
        const raw = e.dataTransfer?.getData('application/x-pb-capability')
            || e.dataTransfer?.getData('text/plain')
            || '';
        if (!raw) return;
        let parsed = null;
        try {
            parsed = JSON.parse(raw);
        } catch (_) {
            parsed = raw;
        }
        const cap = resolveCapabilityFromPayload(parsed);
        if (cap) {
            canvasAddNode(createNodeFromCapability(cap));
        }
    });
}

function renderCanvasFallback() {
    const host = rootEl?.querySelector('#wfsCanvasHost');
    if (!host) return;
    const nodes = state.dag?.nodes || [];
    const edges = state.dag?.edges || [];

    host.innerHTML = `
        <div class="wf-inspector-body">
            <div class="wf-field-hint">Kéo thả năng lực từ bảng bên trái hoặc nhấn <strong>+ Thêm</strong> để thêm bước.</div>
            <div class="wf-palette-list">
                ${nodes.map((n) => {
                    const nid = normalizeNodeId(n);
                    const st = state.stepStatuses[nid] || '';
                    const selected = state.selectedNodeId === nid;
                    return `
                        <button type="button"
                            class="wf-palette-item ${selected ? 'is-active' : ''}"
                            data-wfs-select-node="${esc(nid)}">
                            <span class="wf-palette-item-label">${esc(n.label || nid)}</span>
                            <span class="wf-palette-item-hint">${esc(n.capability_id || normalizeNodeType(n))}</span>
                            ${st ? `<span class="wf-risk-badge is-${esc(STEP_STATUS_META[st]?.riskTone || 'low')}">${esc(STEP_STATUS_META[st]?.label || st)}</span>` : ''}
                        </button>
                    `;
                }).join('')}
            </div>
            <div class="wf-expr-chips">
                ${edges.map((e) => `<span class="wf-expr-chip">${esc(e.from)} → ${esc(e.to)}${e.condition ? ` (${esc(e.condition)})` : ''}</span>`).join('')}
            </div>
        </div>
    `;
}

// ---------------------------------------------------------------------------
// Dynamic Node Palette Rendering
// ---------------------------------------------------------------------------

function groupCapabilitiesForPalette() {
    const query = String(state.paletteSearch || '').trim().toLowerCase();
    const matchesQuery = (cap) => {
        if (!query) return true;
        const hay = `${cap.capability_id || ''} ${cap.display_name || ''} ${cap.title || ''} ${cap.description || ''} ${cap.category || ''}`.toLowerCase();
        return hay.includes(query);
    };

    const triggerLogic = [];
    const builtinServer = [];
    const registeredClients = [];

    for (const cap of SYNTHETIC_CONTROL_CAPABILITIES) {
        if (matchesQuery(cap)) triggerLogic.push(cap);
    }

    for (const cap of state.capabilities || []) {
        if (!matchesQuery(cap)) continue;
        const ntype = String(cap.node_type || '').toLowerCase();
        const src = String(cap.source || (cap.builtin ? 'builtin' : 'client')).toLowerCase();
        const cat = String(cap.category || '').toLowerCase();

        if (src === 'client' || ntype === 'client_action' || cap.builtin === false) {
            registeredClients.push(cap);
        } else if (
            ['trigger', 'sink', 'condition', 'switch', 'parallel', 'join', 'loop', 'approval'].includes(ntype)
            || ['logic', 'governance', 'trigger'].includes(cat)
        ) {
            triggerLogic.push(cap);
        } else {
            builtinServer.push(cap);
        }
    }

    return { triggerLogic, builtinServer, registeredClients };
}

function renderStatusDotHtml(status) {
    const clean = String(status || 'offline').toLowerCase();
    const cls = clean === 'online' ? 'is-online' : (clean === 'paused' ? 'is-paused' : 'is-offline');
    const title = clean === 'online' ? 'Online' : (clean === 'paused' ? 'Paused' : 'Offline');
    return `<span class="wf-status-dot ${cls}" title="${esc(title)}" aria-label="${esc(title)}"></span>`;
}

function renderRiskBadgeHtml(riskLevel, requiresApproval = false) {
    const risk = String(riskLevel || 'low').toLowerCase();
    const cls = risk === 'high' ? 'is-high' : (risk === 'medium' ? 'is-medium' : 'is-low');
    const text = risk === 'high' ? 'High' : (risk === 'medium' ? 'Medium' : 'Low');
    return `<span class="wf-risk-badge ${cls}" title="${requiresApproval ? 'Yêu cầu phê duyệt trước khi chạy' : ''}">${esc(text)}${requiresApproval ? ' · Duyệt' : ''}</span>`;
}

function renderPaletteCardHtml(cap, readOnly) {
    const capId = String(cap.capability_id || '');
    const title = String(cap.display_name || cap.title || capId);
    const isClient = cap.source === 'client' || cap.node_type === 'client_action' || cap.builtin === false;
    const rawAvailability = String(cap.status_badge || cap.availability || 'offline').trim().toLowerCase();
    const availability = (rawAvailability === 'online' || rawAvailability === 'paused' || rawAvailability === 'offline')
        ? rawAvailability
        : 'offline';
    const onlineCount = Number(cap.online_client_count || 0);
    const statusEmoji = availability === 'online' ? '🟢' : (availability === 'paused' ? '🟡' : '⚪');

    return `
        <li class="wf-palette-item"
            draggable="${readOnly ? 'false' : 'true'}"
            data-wfs-cap-id="${esc(capId)}"
            title="${esc(cap.description || title)}${isClient ? ` (${statusEmoji} ${esc(availability)}${onlineCount > 0 ? `: ${onlineCount}` : ''})` : ''}">
            ${isClient ? renderStatusDotHtml(availability) : ''}
            <span class="wf-palette-item-label">${esc(title)}</span>
            ${renderRiskBadgeHtml(cap.risk_level || cap.risk_badge, Boolean(cap.requires_approval))}
            ${!readOnly ? `
                <button type="button"
                    class="wf-btn wf-btn--ghost wf-btn--sm"
                    data-wfs-add-cap="${esc(capId)}"
                    aria-label="Thêm bước ${esc(title)} vào Canvas">
                    + Thêm
                </button>
            ` : ''}
        </li>
    `;
}

function renderPalettePaneHtml(readOnly) {
    const { triggerLogic, builtinServer, registeredClients } = groupCapabilitiesForPalette();
    return `
        <aside class="wf-pane wf-palette" aria-label="Bảng năng lực quy trình">
            <div class="wf-palette-header">
                <div class="wf-topbar-title">
                    <h3 class="wf-palette-title">Năng lực (Palette)</h3>
                    <button type="button" class="wf-btn wf-btn--ghost wf-btn--sm" data-wfs-action="refresh-caps" title="Làm mới danh sách năng lực">
                        Làm mới
                    </button>
                </div>
                <input type="search"
                    id="wfsPaletteSearch"
                    class="wf-palette-search"
                    placeholder="Tìm node, năng lực..."
                    value="${esc(state.paletteSearch)}"
                    aria-label="Tìm kiếm năng lực workflow" />
            </div>
            <div class="wf-palette-scroll">
                <section class="wf-palette-group">
                    <h4 class="wf-palette-group-title"><span>Trigger &amp; Logic</span><span>${triggerLogic.length}</span></h4>
                    <ul class="wf-palette-list">
                        ${triggerLogic.length > 0
                            ? triggerLogic.map((c) => renderPaletteCardHtml(c, readOnly)).join('')
                            : '<li class="wf-field-hint">Không khớp bộ lọc.</li>'}
                    </ul>
                </section>
                <section class="wf-palette-group">
                    <h4 class="wf-palette-group-title"><span>Built-in Server</span><span>${builtinServer.length}</span></h4>
                    <ul class="wf-palette-list">
                        ${builtinServer.length > 0
                            ? builtinServer.map((c) => renderPaletteCardHtml(c, readOnly)).join('')
                            : '<li class="wf-field-hint">Không có năng lực Built-in phù hợp.</li>'}
                    </ul>
                </section>
                <section class="wf-palette-group">
                    <h4 class="wf-palette-group-title"><span>Registered Clients</span><span>${registeredClients.length}</span></h4>
                    <ul class="wf-palette-list">
                        ${registeredClients.length > 0
                            ? registeredClients.map((c) => renderPaletteCardHtml(c, readOnly)).join('')
                            : `<li class="wf-field-hint">Chưa có Client Runner đã duyệt cho <code>${esc(state.projectId)}</code>.</li>`}
                    </ul>
                </section>
            </div>
            <div class="wf-palette-footer">
                Kéo thả lên Canvas hoặc nhấn <strong>+ Thêm</strong>
            </div>
        </aside>
    `;
}

// ---------------------------------------------------------------------------
// Inspector Rendering (`workflow_inspector.js` + Authenticated Artifact Blob)
// ---------------------------------------------------------------------------

function isViewingOlderVersion() {
    if (!state.currentWorkflow || !state.viewingVersionNum) return false;
    const latest = Number(state.currentWorkflow.latest_version || 1);
    return Number(state.viewingVersionNum) < latest;
}

function formatStepLogEntryText(entry) {
    const timePart = formatEpoch(entry?.ts).split(' ').pop() || '';
    const lvl = sanitizeLogLevel(entry?.level, 'info').toUpperCase();
    return `${timePart ? `[${timePart}] ` : ''}[${lvl}] ${String(entry?.message || '')}`;
}

function appendInspectorStepLogDom(nid, incomingStepRunId, entry, totalCount) {
    if (state.selectedNodeId !== nid) return true;
    const host = rootEl?.querySelector('#wfsInspectorHost');
    if (!host) return false;

    const currentStepRunId = String(state.stepDetailsByNode[nid]?.step_run_id || '');
    if (incomingStepRunId && currentStepRunId && incomingStepRunId !== currentStepRunId) {
        return true;
    }

    let logContainer = host.querySelector('.wf-run-logs[role="log"]');
    const runPanel = host.querySelector('.wf-inspector-run-panel');

    if (!logContainer && runPanel) {
        const logBlock = document.createElement('div');
        logBlock.className = 'wf-run-logs-block';

        const logTitle = document.createElement('div');
        logTitle.className = 'wf-field-label';
        logTitle.textContent = `Nhật ký thực thi (${Math.min(totalCount, MAX_LIVE_LOG_DOM_LINES)} dòng)`;
        logBlock.appendChild(logTitle);

        logContainer = document.createElement('div');
        logContainer.className = 'wf-run-logs';
        logContainer.setAttribute('role', 'log');
        logBlock.appendChild(logContainer);

        const artSection = runPanel.querySelector('.wf-run-artifacts');
        if (artSection) {
            runPanel.insertBefore(logBlock, artSection);
        } else {
            runPanel.appendChild(logBlock);
        }
    }

    if (!logContainer) return false;

    const isPre = logContainer.tagName === 'PRE';
    const lineEl = document.createElement(isPre ? 'span' : 'div');
    lineEl.className = `wf-run-log-line is-${logLevelCssClass(entry?.level)}`;
    lineEl.textContent = formatStepLogEntryText(entry);

    if (isPre && logContainer.childNodes.length > 0) {
        logContainer.appendChild(document.createTextNode('\n'));
    }
    logContainer.appendChild(lineEl);

    const lines = logContainer.querySelectorAll('.wf-run-log-line');
    let excess = lines.length - MAX_LIVE_LOG_DOM_LINES;
    while (excess > 0 && logContainer.firstChild) {
        const first = logContainer.firstChild;
        if (first.nodeType === 1 && first.classList?.contains('wf-run-log-line')) {
            excess -= 1;
        }
        logContainer.removeChild(first);
        if (isPre && logContainer.firstChild && logContainer.firstChild.nodeType === 3 && logContainer.firstChild.textContent === '\n') {
            logContainer.removeChild(logContainer.firstChild);
        }
    }

    const logBlock = logContainer.closest('.wf-run-logs-block, .wf-field');
    const titleEl = logBlock?.querySelector('.wf-field-label');
    if (titleEl) {
        const renderedCount = Math.min(totalCount, MAX_LIVE_LOG_DOM_LINES);
        titleEl.textContent = runPanel
            ? `Nhật ký thực thi (${renderedCount} dòng)`
            : `Live Logs (${renderedCount})`;
    }

    logContainer.scrollTop = logContainer.scrollHeight;
    return true;
}

function renderInspectorArea() {
    destroyInspectorCleanup();
    const host = rootEl?.querySelector('#wfsInspectorHost');
    if (!host) return;

    const perms = resolvePermissions();
    const readOnly = perms.readOnly || isViewingOlderVersion();
    const selectedNode = state.selectedNodeId
        ? (state.dag?.nodes || []).find((n) => normalizeNodeId(n) === state.selectedNodeId)
        : null;

    if (!selectedNode) {
        const wf = state.currentWorkflow;
        host.innerHTML = `
            <div class="wf-inspector-empty">
                <p><strong>${esc(wf?.name || 'Bản nháp chưa lưu')}</strong></p>
                <p>Dự án: <code>${esc(state.projectId)}</code> · ${wf ? `v${esc(state.viewingVersionNum || wf.latest_version || 1)}` : 'Draft'}</p>
                <p>${(state.dag?.nodes || []).length} nodes · ${(state.dag?.edges || []).length} edges</p>
                <p>Chọn một Node trên Canvas để cấu hình tham số, chèn biến upstream hoặc xem logs / artifacts trực tiếp.</p>
            </div>
            ${state.runFeed.length > 0 ? `
                <div class="wf-field">
                    <span class="wf-field-label">Nhật ký phiên chạy</span>
                    <pre class="wf-run-logs">${state.runFeed.slice(0, 30).map((f) => `<span class="wf-run-log-line is-${esc(logLevelCssClass(f.level))}">[${esc(formatEpoch(f.ts).split(' ').pop() || '')}] ${esc(f.message)}</span>`).join('\n')}</pre>
                </div>
            ` : ''}
        `;
        return;
    }

    const nid = normalizeNodeId(selectedNode);
    const capability = findCapabilityForNode(selectedNode);
    const upstreamNodes = computeUpstreamNodes(state.dag, nid);
    const stepRun = state.stepDetailsByNode[nid] || null;

    host.innerHTML = `
        <div id="wfsInspectorFormSlot"></div>
        <div id="wfsInspectorFallbackRunSlot"></div>
    `;

    const formSlot = host.querySelector('#wfsInspectorFormSlot');
    if (typeof studioDeps.renderNodeInspector === 'function' && formSlot) {
        const ret = studioDeps.renderNodeInspector(formSlot, {
            node: deepClone(selectedNode),
            capability: capability ? deepClone(capability) : null,
            upstreamNodes: deepClone(upstreamNodes),
            stepRun: stepRun ? deepClone(stepRun) : null,
            readOnly,
            onChangeNode: (updatedNode) => {
                if (readOnly || !updatedNode) return;
                canvasUpdateNode(nid, updatedNode);
            },
            onDeleteNode: readOnly ? null : () => canvasDeleteNode(nid),
            onLoadArtifactBlob: async (artifactId) => {
                // Returns authenticated Blob so workflow_inspector creates & revokes its own object URL safely (INV-WF-12)
                const rec = await fetchArtifactBlobRecord(artifactId, state.projectId);
                return rec.blob;
            },
        });
        if (typeof ret === 'function') {
            inspectorCleanup = ret;
        }
    } else if (formSlot) {
        renderFallbackNodeInspector(formSlot, selectedNode, capability, upstreamNodes, readOnly);
    }

    // Only render studio fallback step-run panel if inspector didn't render its own `.wf-inspector-run-panel`
    if (!formSlot?.querySelector('.wf-inspector-run-panel') && stepRun) {
        renderFallbackStepRunPanel(host.querySelector('#wfsInspectorFallbackRunSlot'), stepRun);
    }
}

function renderFallbackNodeInspector(slot, node, capability, upstreamNodes, readOnly) {
    const nid = normalizeNodeId(node);
    const inputJson = JSON.stringify(node.input || {}, null, 2);
    slot.innerHTML = `
        <div class="wf-field">
            <span class="wf-field-label">Node ID · ${esc(node.capability_id || normalizeNodeType(node))}</span>
            <input type="text" id="wfsFallbackLabel" value="${esc(node.label || '')}" ${readOnly ? 'disabled' : ''} />
        </div>
        ${upstreamNodes.length > 0 ? `
            <div class="wf-expr-chips">
                ${upstreamNodes.map((u) => `<span class="wf-expr-chip">{{steps.${esc(normalizeNodeId(u))}.output}}</span>`).join('')}
            </div>
        ` : ''}
        <div class="wf-field">
            <span class="wf-field-label">Input JSON</span>
            <textarea id="wfsFallbackInputJson" rows="7" ${readOnly ? 'disabled' : ''}>${esc(inputJson)}</textarea>
            ${capability?.description ? `<span class="wf-field-hint">${esc(capability.description)}</span>` : ''}
        </div>
        ${!readOnly ? `
            <div class="wf-topbar-actions">
                <button type="button" class="wf-btn wf-btn--primary wf-btn--sm" id="wfsFallbackApplyBtn">Áp dụng</button>
                <button type="button" class="wf-btn wf-btn--danger wf-btn--sm" data-wfs-delete-node="${esc(nid)}">Xóa node</button>
            </div>
        ` : ''}
    `;

    slot.querySelector('#wfsFallbackApplyBtn')?.addEventListener('click', () => {
        const labelVal = slot.querySelector('#wfsFallbackLabel')?.value || node.label;
        const rawJson = slot.querySelector('#wfsFallbackInputJson')?.value || '{}';
        try {
            const parsed = rawJson.trim() ? JSON.parse(rawJson) : {};
            canvasUpdateNode(nid, { ...node, label: labelVal, input: parsed });
            PBWorkbench.showToast('Đã cập nhật cấu hình node.', 'success', 1800);
        } catch (err) {
            PBWorkbench.showToast(`JSON không hợp lệ: ${err?.message || ''}`, 'error');
        }
    });
}

function renderFallbackStepRunPanel(slot, step) {
    if (!slot || !step) return;
    const st = String(step.status || 'pending');
    const meta = STEP_STATUS_META[st] || { label: st, riskTone: 'low' };
    const logs = Array.isArray(step.logs_tail) ? step.logs_tail : [];
    const artifacts = Array.isArray(step.artifacts) ? step.artifacts : [];

    slot.innerHTML = `
        <div class="wf-field">
            <span class="wf-field-label">Kết quả thực thi bước</span>
            <div><span class="wf-risk-badge is-${esc(meta.riskTone)}">${esc(meta.label)}</span> ${step.assigned_client_id ? `<code>${esc(step.assigned_client_id)}</code>` : ''}</div>
            ${step.error_detail ? `<div class="wf-field-error">${esc(step.error_code ? `${step.error_code}: ` : '')}${esc(step.error_detail)}</div>` : ''}
        </div>
        ${logs.length > 0 ? `
            <div class="wf-field">
                <span class="wf-field-label">Live Logs (${logs.length})</span>
                <pre class="wf-run-logs" role="log">${logs.map((entry) => {
                    const lvl = sanitizeLogLevel(typeof entry === 'object' ? entry.level : 'info', 'info');
                    const msg = typeof entry === 'object' ? (entry.message || JSON.stringify(entry)) : String(entry);
                    return `<span class="wf-run-log-line is-${esc(logLevelCssClass(lvl))}">[${esc(lvl)}] ${esc(msg)}</span>`;
                }).join('\n')}</pre>
            </div>
        ` : ''}
        ${step.output && Object.keys(step.output).length > 0 ? `
            <div class="wf-field">
                <span class="wf-field-label">Output (DLP-masked)</span>
                <pre class="wf-run-logs">${esc(JSON.stringify(step.output, null, 2))}</pre>
            </div>
        ` : ''}
        ${artifacts.length > 0 ? `
            <div class="wf-field">
                <span class="wf-field-label">Artifacts (${artifacts.length})</span>
                ${artifacts.map((art) => {
                    const aid = String(art.artifact_id || art.id || '');
                    const fname = String(art.filename || art.name || aid);
                    const isImage = String(art.content_type || '').toLowerCase().startsWith('image/') || /\.(png|jpe?g|webp|gif)$/i.test(fname);
                    return `
                        <figure class="wf-artifact-preview">
                            ${isImage ? `<div data-wfs-thumb-for="${esc(aid)}">Đang tải ảnh bảo mật...</div>` : ''}
                            <figcaption>${esc(fname)} · ${esc(formatBytes(art.size_bytes || art.size))}</figcaption>
                            <div class="wf-topbar-actions">
                                ${isImage ? `<button type="button" class="wf-btn wf-btn--sm" data-wfs-preview-artifact="${esc(aid)}">Xem lớn</button>` : ''}
                                <button type="button" class="wf-btn wf-btn--sm" data-wfs-download-artifact="${esc(aid)}">Tải về</button>
                            </div>
                        </figure>
                    `;
                }).join('')}
            </div>
        ` : ''}
    `;

    slot.querySelectorAll('[data-wfs-thumb-for]').forEach((thumbEl) => {
        const aid = thumbEl.getAttribute('data-wfs-thumb-for');
        if (!aid) return;
        fetchArtifactBlobRecord(aid, state.projectId)
            .then((rec) => {
                if (!thumbEl.isConnected) return;
                thumbEl.textContent = '';
                const img = document.createElement('img');
                img.src = rec.blobUrl;
                img.alt = 'Workflow artifact preview';
                thumbEl.appendChild(img);
            })
            .catch(() => {
                if (thumbEl.isConnected) thumbEl.textContent = 'Không thể xem trước ảnh.';
            });
    });
}

// ---------------------------------------------------------------------------
// Live Run Status Banner & Dirty Indicator
// ---------------------------------------------------------------------------

function renderLiveRunBannerHtml() {
    const run = state.activeRun;
    if (!run) return '';
    const perms = resolvePermissions();
    const st = String(run.status || 'queued');
    const meta = RUN_STATUS_META[st] || { label: st, riskTone: 'low' };
    const isActive = ACTIVE_RUN_STATUSES.has(st);

    const stepVals = Object.values(state.stepStatuses || {});
    const totalSteps = stepVals.length;
    const doneSteps = stepVals.filter((s) => s === 'done' || s === 'skipped').length;

    const pendingApproval = run.pending_approval
        || state.approvals.find((a) => a.run_id === run.run_id && a.status === 'pending')
        || null;

    return `
        <div class="wf-topbar" id="wfsLiveRunBanner" role="status" aria-live="polite">
            <div class="wf-topbar-title">
                <span class="wf-risk-badge is-${esc(meta.riskTone)}">${esc(meta.label)}</span>
                <span class="wf-version-badge">${esc(run.run_id)}</span>
                <span class="wf-field-hint">v${esc(run.version_num || 1)} · ${doneSteps}/${totalSteps} bước · ${esc(formatDuration(run.started_at || run.created_at, run.finished_at))}</span>
                ${state.sseConnected ? `<span class="wf-status-dot is-online" title="SSE Live"></span><span class="wf-field-hint">SSE Live</span>` : ''}
                ${run.error_detail ? `<span class="wf-field-error" title="${esc(run.error_detail)}">${esc(run.error_detail)}</span>` : ''}
            </div>
            <div class="wf-topbar-actions">
                ${st === 'waiting_approval' && pendingApproval && perms.canApprove ? `
                    <button type="button" class="wf-btn wf-btn--success wf-btn--sm" data-wfs-approve-id="${esc(pendingApproval.approval_id)}">
                        Phê duyệt ngay
                    </button>
                    <button type="button" class="wf-btn wf-btn--danger wf-btn--sm" data-wfs-open-reject-id="${esc(pendingApproval.approval_id)}">
                        Từ chối
                    </button>
                ` : ''}
                ${isActive && perms.canKill ? `
                    <button type="button" class="wf-btn wf-btn--danger wf-btn--sm" data-wfs-kill-run="${esc(run.run_id)}">
                        Dừng khẩn cấp (Kill Run)
                    </button>
                ` : ''}
                <button type="button" class="wf-btn wf-btn--ghost wf-btn--sm" data-wfs-action="clear-run-monitor">
                    Đóng
                </button>
            </div>
        </div>
    `;
}

function updateLiveRunBannerDom() {
    const slot = rootEl?.querySelector('#wfsRunBannerSlot');
    if (!slot) return;
    slot.innerHTML = renderLiveRunBannerHtml();
}

function updateDirtyBadgeDom() {
    const badge = rootEl?.querySelector('#wfsVersionStatusBadge');
    if (!badge) return;
    const verLabel = state.currentWorkflow
        ? `v${state.viewingVersionNum || state.currentWorkflow.latest_version || 1}`
        : 'Draft';
    badge.textContent = state.dirty ? `${verLabel} · Chưa lưu` : verLabel;
    badge.classList.toggle('is-dirty', Boolean(state.dirty));
}

// ---------------------------------------------------------------------------
// Sub-View Renderers (Canvas, Runs, Clients, Templates, Approvals)
// ---------------------------------------------------------------------------

function renderVersionDiffBarHtml() {
    if (!state.showVersionDiff || !state.currentWorkflow || state.versions.length < 2) return '';
    const latestNum = Number(state.currentWorkflow.latest_version || 1);
    const currentNum = Number(state.viewingVersionNum || latestNum);
    const compareNum = currentNum === latestNum ? Math.max(1, latestNum - 1) : latestNum;

    const verA = state.versions.find((v) => Number(v.version_num ?? v.version) === Math.min(currentNum, compareNum));
    const verB = state.versions.find((v) => Number(v.version_num ?? v.version) === Math.max(currentNum, compareNum));
    if (!verA || !verB) return '';

    const diff = computeDagDiff(verA.dag, verB.dag);
    return `
        <div class="wf-topbar">
            <div class="wf-topbar-title">
                <strong>Diff v${esc(verA.version_num)} → v${esc(verB.version_num)}</strong>
                <span class="wf-risk-badge is-low">+ Nodes: ${diff.addedNodes.length ? esc(diff.addedNodes.join(', ')) : '0'}</span>
                <span class="wf-risk-badge is-medium">~ Sửa: ${diff.modifiedNodes.length ? esc(diff.modifiedNodes.join(', ')) : '0'}</span>
                <span class="wf-risk-badge is-high">- Xóa: ${diff.removedNodes.length ? esc(diff.removedNodes.join(', ')) : '0'}</span>
                <span class="wf-version-badge">Edges +${diff.addedEdges.length} / -${diff.removedEdges.length}</span>
            </div>
            <div class="wf-topbar-actions">
                <button type="button" class="wf-btn wf-btn--ghost wf-btn--sm" data-wfs-action="toggle-diff">Đóng Diff</button>
            </div>
        </div>
    `;
}

function renderCanvasSubViewHtml(perms) {
    const viewingOld = isViewingOlderVersion();
    const readOnly = perms.readOnly || viewingOld;
    const latestNum = Number(state.currentWorkflow?.latest_version || 1);

    return `
        ${viewingOld ? `
            <div class="wf-topbar">
                <div class="wf-topbar-title">
                    <span class="wf-risk-badge is-medium">Chỉ xem</span>
                    <span>Đang xem phiên bản cũ <strong>v${esc(state.viewingVersionNum)}</strong> (Mới nhất: v${esc(latestNum)})</span>
                </div>
                <div class="wf-topbar-actions">
                    <button type="button" class="wf-btn wf-btn--sm" data-wfs-action="toggle-diff">So sánh với v${esc(latestNum)}</button>
                    ${perms.canDesign ? `
                        <button type="button" class="wf-btn wf-btn--primary wf-btn--sm" data-wfs-action="republish-version">
                            Khôi phục phiên bản (Republish)
                        </button>
                    ` : ''}
                    <button type="button" class="wf-btn wf-btn--ghost wf-btn--sm" data-wfs-select-version="${esc(latestNum)}">
                        Về bản mới nhất
                    </button>
                </div>
            </div>
        ` : ''}
        ${renderVersionDiffBarHtml()}
        ${renderPalettePaneHtml(readOnly)}
        <section class="wf-pane wf-canvas-wrap" aria-label="Vùng thiết kế DAG">
            <div id="wfsCanvasHost" class="wf-canvas-viewport"></div>
            <div class="wf-canvas-hint">Kéo port nối cạnh · Cuộn chuột zoom · Kéo nền pan</div>
            <div class="wf-canvas-toolbar" role="toolbar" aria-label="Công cụ Canvas">
                <button type="button" class="wf-canvas-toolbar-btn" data-wfs-canvas-cmd="undo" ${readOnly ? 'disabled' : ''} title="Hoàn tác">Undo</button>
                <button type="button" class="wf-canvas-toolbar-btn" data-wfs-canvas-cmd="redo" ${readOnly ? 'disabled' : ''} title="Làm lại">Redo</button>
                <span class="wf-canvas-toolbar-sep" aria-hidden="true"></span>
                <button type="button" class="wf-canvas-toolbar-btn" data-wfs-canvas-cmd="zoomOut" title="Thu nhỏ">−</button>
                <button type="button" class="wf-canvas-toolbar-btn" data-wfs-canvas-cmd="zoomIn" title="Phóng to">+</button>
                <button type="button" class="wf-canvas-toolbar-btn" data-wfs-canvas-cmd="fit" title="Căn vừa khung">Fit</button>
                <button type="button" class="wf-canvas-toolbar-btn" data-wfs-canvas-cmd="autoLayout" ${readOnly ? 'disabled' : ''} title="Tự động sắp xếp DAG">Layout</button>
                ${state.versions.length >= 2 ? `
                    <span class="wf-canvas-toolbar-sep" aria-hidden="true"></span>
                    <button type="button" class="wf-canvas-toolbar-btn" data-wfs-action="toggle-diff" title="So sánh phiên bản">Diff</button>
                ` : ''}
            </div>
        </section>
        <aside class="wf-pane wf-inspector" aria-label="Cấu hình node & Kết quả chạy">
            <div class="wf-inspector-header">
                <h3 class="wf-inspector-title">Inspector &amp; Kết quả bước</h3>
            </div>
            <div id="wfsInspectorHost" class="wf-inspector-body"></div>
        </aside>
    `;
}

function renderRunsSubViewHtml(perms) {
    const wfNameById = new Map(state.workflows.map((w) => [w.workflow_id, w.name]));
    return `
        <section class="wf-pane" data-wfs-span-full="1">
            <div class="wf-inspector-header">
                <h3 class="wf-inspector-title">Lịch sử chạy quy trình (${state.runs.length})</h3>
                <div class="wf-topbar-spacer"></div>
                <select id="wfsRunsStatusFilter" class="wf-select" aria-label="Lọc trạng thái chạy">
                    <option value="all" ${state.runsFilterStatus === 'all' ? 'selected' : ''}>Tất cả trạng thái</option>
                    <option value="running" ${state.runsFilterStatus === 'running' ? 'selected' : ''}>Đang chạy</option>
                    <option value="waiting_approval" ${state.runsFilterStatus === 'waiting_approval' ? 'selected' : ''}>Chờ phê duyệt</option>
                    <option value="done" ${state.runsFilterStatus === 'done' ? 'selected' : ''}>Hoàn tất</option>
                    <option value="failed" ${state.runsFilterStatus === 'failed' ? 'selected' : ''}>Thất bại</option>
                    <option value="killed" ${state.runsFilterStatus === 'killed' ? 'selected' : ''}>Đã Kill</option>
                </select>
                <label class="wf-field-hint">
                    <input type="checkbox" id="wfsRunsWfOnly" ${state.runsFilterWorkflowOnly ? 'checked' : ''} />
                    Chỉ quy trình đang chọn
                </label>
                <button type="button" class="wf-btn wf-btn--sm" data-wfs-action="refresh-runs">Làm mới</button>
            </div>
            <div class="wf-inspector-body">
                ${state.runsLoading ? `<div class="wf-inspector-empty">Đang tải lịch sử chạy...</div>` : (
                    state.runs.length === 0 ? `<div class="wf-inspector-empty">Chưa có phiên chạy nào trong dự án <code>${esc(state.projectId)}</code>.</div>` : `
                        <div class="wf-clients-table-wrap">
                            <table class="wf-clients-table">
                                <thead>
                                    <tr>
                                        <th>Run ID</th>
                                        <th>Quy trình</th>
                                        <th>Phiên bản</th>
                                        <th>Trạng thái</th>
                                        <th>Người chạy</th>
                                        <th>Thời điểm</th>
                                        <th>Thời lượng</th>
                                        <th>Thao tác</th>
                                    </tr>
                                </thead>
                                <tbody>
                                    ${state.runs.map((r) => {
                                        const st = String(r.status || 'queued');
                                        const meta = RUN_STATUS_META[st] || { label: st, riskTone: 'low' };
                                        const isActive = ACTIVE_RUN_STATUSES.has(st);
                                        const wfLabel = wfNameById.get(r.workflow_id) || r.workflow_id;
                                        return `
                                            <tr>
                                                <td class="wf-cell-mono">${esc(r.run_id)}</td>
                                                <td>${esc(wfLabel)}</td>
                                                <td class="wf-cell-mono">v${esc(r.version_num || 1)}</td>
                                                <td><span class="wf-risk-badge is-${esc(meta.riskTone)}">${esc(meta.label)}</span></td>
                                                <td>${esc(r.triggered_by || '—')} <span class="wf-field-hint">(${esc(r.trigger_type || 'manual')})</span></td>
                                                <td class="wf-cell-mono">${esc(formatEpoch(r.created_at))}</td>
                                                <td class="wf-cell-mono">${esc(formatDuration(r.started_at || r.created_at, r.finished_at))}</td>
                                                <td>
                                                    <div class="wf-topbar-actions">
                                                        <button type="button" class="wf-btn wf-btn--sm" data-wfs-watch-run="${esc(r.run_id)}">
                                                            ${isActive ? 'Theo dõi Live' : 'Xem Canvas'}
                                                        </button>
                                                        ${isActive && perms.canKill ? `
                                                            <button type="button" class="wf-btn wf-btn--danger wf-btn--sm" data-wfs-kill-run="${esc(r.run_id)}">Kill</button>
                                                        ` : ''}
                                                    </div>
                                                </td>
                                            </tr>
                                        `;
                                    }).join('')}
                                </tbody>
                            </table>
                        </div>
                    `
                )}
            </div>
        </section>
    `;
}

function renderClientsSubViewHtml(perms) {
    return `
        <section class="wf-pane" data-wfs-span-full="1">
            <div class="wf-inspector-header">
                <h3 class="wf-inspector-title">Clients &amp; Năng lực (${state.clients.length})</h3>
                <div class="wf-topbar-spacer"></div>
                ${perms.canManageClients ? `
                    <button type="button" class="wf-btn wf-btn--primary wf-btn--sm" data-wfs-action="open-enroll-modal">
                        + Tạo mã đăng ký (pb_enr_*)
                    </button>
                ` : ''}
                <button type="button" class="wf-btn wf-btn--sm" data-wfs-action="refresh-clients">Làm mới</button>
            </div>
            <div class="wf-inspector-body">
                ${!perms.canManageClients ? `
                    <div class="wf-field-hint">Chế độ xem danh sách Client. Chỉ <strong>Admin</strong> hoặc <strong>PM</strong> (<code>workflow:manage_clients</code>) có thể tạo mã enroll, phê duyệt hoặc thu hồi runner.</div>
                ` : ''}
                ${state.clientsLoading ? `<div class="wf-inspector-empty">Đang tải danh sách Client Runners...</div>` : (
                    state.clients.length === 0 ? `<div class="wf-inspector-empty">Chưa có Client Runner nào đăng ký cho dự án <code>${esc(state.projectId)}</code>.</div>` : `
                        <div class="wf-clients-table-wrap">
                            <table class="wf-clients-table">
                                <thead>
                                    <tr>
                                        <th>Client Runner</th>
                                        <th>Kết nối</th>
                                        <th>Phê duyệt</th>
                                        <th>Dự án &amp; URL Allowlist</th>
                                        <th>Năng lực đã đăng ký</th>
                                        ${perms.canManageClients ? '<th>Quản trị</th>' : ''}
                                    </tr>
                                </thead>
                                <tbody>
                                    ${state.clients.map((c) => {
                                        const status = String(c.status || 'pending_approval');
                                        const conn = String(c.connection_state || 'offline').toLowerCase();
                                        const statusTone = status === 'approved' ? 'low' : (status === 'pending_approval' ? 'medium' : 'high');
                                        const caps = Array.isArray(c.capabilities) ? c.capabilities : [];
                                        const prefixes = Array.isArray(c.allowed_url_prefixes) ? c.allowed_url_prefixes : [];
                                        const projects = Array.isArray(c.allowed_projects) ? c.allowed_projects : [];

                                        return `
                                            <tr>
                                                <td>
                                                    <strong>${esc(c.display_name || c.client_id)}</strong>
                                                    <div class="wf-cell-mono">${esc(c.client_id)} · ${esc(c.os_name || 'windows')} · ${esc(c.transport || 'ws')}</div>
                                                    <div class="wf-field-hint">${esc(c.hostname || '—')} (${esc(c.last_ip || '—')}) · Jobs: ${esc(c.active_jobs ?? 0)}/${esc(c.max_concurrency ?? 4)}</div>
                                                </td>
                                                <td>
                                                    ${renderStatusDotHtml(conn)} <span>${esc(conn)}</span>
                                                </td>
                                                <td>
                                                    <span class="wf-risk-badge is-${esc(statusTone)}">${esc(status)}</span>
                                                </td>
                                                <td>
                                                    <div class="wf-cell-mono">${projects.length ? esc(projects.join(', ')) : '—'}</div>
                                                    <div class="wf-field-hint">${prefixes.length ? esc(prefixes.join(', ')) : 'Chưa có URL prefix'}</div>
                                                </td>
                                                <td>
                                                    <div class="wf-expr-chips">
                                                        ${caps.length > 0 ? caps.map((cap) => `
                                                            <span class="wf-expr-chip" title="${esc(cap.display_name || cap.capability_id)}">
                                                                ${esc(cap.capability_id)} (${esc(cap.risk_level || 'medium')})
                                                            </span>
                                                        `).join('') : '<span class="wf-field-hint">Chưa khai báo</span>'}
                                                    </div>
                                                </td>
                                                ${perms.canManageClients ? `
                                                    <td>
                                                        <div class="wf-topbar-actions">
                                                            ${status === 'pending_approval' ? `
                                                                <button type="button" class="wf-btn wf-btn--primary wf-btn--sm" data-wfs-approve-client="${esc(c.client_id)}">Phê duyệt</button>
                                                            ` : ''}
                                                            ${status === 'approved' ? `
                                                                <button type="button" class="wf-btn wf-btn--sm" data-wfs-policy-client="${esc(c.client_id)}">Chính sách</button>
                                                            ` : ''}
                                                            ${status !== 'revoked' ? `
                                                                <button type="button" class="wf-btn wf-btn--danger wf-btn--sm" data-wfs-revoke-client="${esc(c.client_id)}">Thu hồi</button>
                                                            ` : ''}
                                                        </div>
                                                    </td>
                                                ` : ''}
                                            </tr>
                                        `;
                                    }).join('')}
                                </tbody>
                            </table>
                        </div>
                    `
                )}
            </div>
        </section>
    `;
}

function renderTemplatesSubViewHtml(perms) {
    const projectTemplates = (state.workflows || []).filter((w) => w.is_template);
    return `
        <section class="wf-pane" data-wfs-span-full="1">
            <div class="wf-inspector-header">
                <h3 class="wf-inspector-title">Mẫu quy trình (Templates)</h3>
            </div>
            <div class="wf-inspector-body">
                <span class="wf-field-label">Mẫu hệ thống tích hợp (${state.templates.length})</span>
                <div class="wf-templates-grid">
                    ${state.templates.length > 0 ? state.templates.map((tpl) => {
                        const nodeCount = Array.isArray(tpl.dag?.nodes) ? tpl.dag.nodes.length : 0;
                        return `
                            <article class="wf-template-card">
                                <h4 class="wf-template-card-title">${esc(tpl.name || tpl.template_id)}</h4>
                                <p class="wf-template-card-desc">${esc(tpl.description || '')}</p>
                                <div class="wf-template-card-meta">
                                    <span>${nodeCount} bước · ${esc(tpl.category || 'standard')}</span>
                                    <span class="wf-topbar-spacer"></span>
                                    ${perms.canDesign ? `
                                        <button type="button" class="wf-btn wf-btn--primary wf-btn--sm" data-wfs-clone-builtin="${esc(tpl.template_id)}">
                                            Nhân bản
                                        </button>
                                    ` : ''}
                                </div>
                            </article>
                        `;
                    }).join('') : '<div class="wf-inspector-empty">Chưa có mẫu hệ thống.</div>'}
                </div>

                <span class="wf-field-label">Mẫu riêng của dự án (${projectTemplates.length})</span>
                <div class="wf-templates-grid">
                    ${projectTemplates.length > 0 ? projectTemplates.map((wf) => `
                        <article class="wf-template-card">
                            <h4 class="wf-template-card-title">${esc(wf.name)}</h4>
                            <p class="wf-template-card-desc">${esc(wf.description || 'Mẫu nội bộ của dự án.')}</p>
                            <div class="wf-template-card-meta">
                                <span>v${esc(wf.latest_version || 1)} · ${esc(wf.created_by || '—')}</span>
                                <span class="wf-topbar-spacer"></span>
                                <button type="button" class="wf-btn wf-btn--sm" data-wfs-open-wf="${esc(wf.workflow_id)}">Mở</button>
                                ${perms.canDesign ? `
                                    <button type="button" class="wf-btn wf-btn--primary wf-btn--sm" data-wfs-clone-project-tpl="${esc(wf.workflow_id)}">Nhân bản</button>
                                ` : ''}
                            </div>
                        </article>
                    `).join('') : '<div class="wf-inspector-empty">Chưa có quy trình nào được đánh dấu là Mẫu trong dự án này.</div>'}
                </div>
            </div>
        </section>
    `;
}

function renderApprovalsSubViewHtml(perms) {
    if (!perms.canApprove) {
        return `
            <section class="wf-pane" data-wfs-span-full="1">
                <div class="wf-inspector-body">
                    <div class="wf-field-hint">Chỉ <strong>Admin</strong> hoặc <strong>PM</strong> (<code>workflow:approve_high_risk</code>) mới có quyền phê duyệt bước rủi ro cao.</div>
                </div>
            </section>
        `;
    }
    return `
        <section class="wf-pane" data-wfs-span-full="1">
            <div id="wfsApprovalsMountHost" class="wf-inspector-body"></div>
        </section>
    `;
}

async function mountApprovalsIntoDom() {
    destroyApprovalsCleanup();
    const host = rootEl?.querySelector('#wfsApprovalsMountHost');
    if (!host) return;

    const perms = resolvePermissions();
    if (!perms.canApprove) return;

    const mountToken = ++approvalsMountToken;

    const hookCtx = {
        projectId: state.projectId,
        account: perms.account,
        apiJson: approvalsApiJson,
        copyText: typeof PBWorkbench.copyText === 'function' ? PBWorkbench.copyText : copyTextSafe,
        onToast: (msg, type, durationMs) => PBWorkbench.showToast(msg, type, durationMs),
        onCountChange: (pendingCount) => {
            setPendingApprovalCount(pendingCount, { dispatchEvent: true });
        },
        onOpenRun: (runId) => {
            if (runId) {
                attachRunMonitor(String(runId), { switchToCanvas: true });
            }
        },
        onDecided: async () => {
            await loadApprovals();
            if (state.activeRun?.run_id) await refreshRunDetail(state.activeRun.run_id);
        },
    };

    if (typeof externalApprovalsMountFn === 'function') {
        const cleanup = await externalApprovalsMountFn(host, hookCtx);
        if (mountToken !== approvalsMountToken || !host.isConnected || state.activeView !== 'approvals') {
            if (typeof cleanup === 'function') {
                try { cleanup(); } catch (_) { /* noop */ }
            }
            return;
        }
        if (typeof cleanup === 'function') approvalsCleanup = cleanup;
        return;
    }

    const phase4Mod = await loadPhase4ApprovalsModule();
    if (mountToken !== approvalsMountToken || !host.isConnected || state.activeView !== 'approvals') {
        return;
    }

    const mountFn = phase4Mod?.mountApprovalsView
        || phase4Mod?.default?.mountApprovalsView
        || phase4Mod?.mount
        || phase4Mod?.default?.mount;
    const unmountFn = phase4Mod?.unmountApprovalsView
        || phase4Mod?.default?.unmountApprovalsView
        || null;
    studioDeps.unmountApprovalsView = typeof unmountFn === 'function' ? unmountFn : null;

    if (typeof mountFn === 'function') {
        approvalsMountedByPhase4 = true;
        const cleanup = await mountFn(host, hookCtx);
        if (mountToken !== approvalsMountToken || !host.isConnected || state.activeView !== 'approvals') {
            if (typeof cleanup === 'function') {
                try { cleanup(); } catch (_) { /* noop */ }
            }
            if (typeof studioDeps.unmountApprovalsView === 'function') {
                try { studioDeps.unmountApprovalsView(); } catch (_) { /* noop */ }
            }
            approvalsMountedByPhase4 = false;
            return;
        }
        if (typeof cleanup === 'function') {
            approvalsCleanup = cleanup;
        } else if (typeof studioDeps.unmountApprovalsView === 'function') {
            approvalsCleanup = () => studioDeps.unmountApprovalsView();
        }
        return;
    }

    await loadApprovals();
    if (mountToken !== approvalsMountToken || !host.isConnected || state.activeView !== 'approvals') {
        return;
    }
    renderBuiltInApprovalsInbox(host);
}

function renderBuiltInApprovalsInbox(host) {
    const pending = state.approvals.filter((a) => a.status === 'pending');
    const history = state.approvals.filter((a) => a.status !== 'pending');

    host.innerHTML = `
        <div class="wf-topbar-title">
            <h3 class="wf-inspector-title">Hộp thư Phê duyệt High-Risk (${pending.length} đang chờ)</h3>
            <span class="wf-topbar-spacer"></span>
            <button type="button" class="wf-btn wf-btn--sm" data-wfs-action="refresh-approvals">Làm mới</button>
        </div>

        ${state.approvalsLoading ? `<div class="wf-inspector-empty">Đang tải yêu cầu phê duyệt...</div>` : (
            pending.length === 0 ? `<div class="wf-inspector-empty">Không có yêu cầu phê duyệt nào đang chờ.</div>` : `
                <div class="wf-templates-grid">
                    ${pending.map((a) => `
                        <article class="wf-template-card">
                            <div class="wf-topbar-title">
                                <h4 class="wf-template-card-title">${esc(a.capability_id)}</h4>
                                ${renderRiskBadgeHtml(a.risk_level, true)}
                            </div>
                            <div class="wf-field-hint">ID: <code>${esc(a.approval_id)}</code> · Run: <code>${esc(a.run_id)}</code> · Bởi: <strong>${esc(a.requested_by || '—')}</strong></div>
                            <pre class="wf-run-logs">${esc(JSON.stringify(a.request_summary || {}, null, 2))}</pre>
                            <div class="wf-topbar-actions">
                                <button type="button" class="wf-btn wf-btn--success wf-btn--sm" data-wfs-approve-id="${esc(a.approval_id)}">Phê duyệt</button>
                                <button type="button" class="wf-btn wf-btn--danger wf-btn--sm" data-wfs-open-reject-id="${esc(a.approval_id)}">Từ chối</button>
                                <button type="button" class="wf-btn wf-btn--ghost wf-btn--sm" data-wfs-watch-run="${esc(a.run_id)}">Xem Run</button>
                            </div>
                        </article>
                    `).join('')}
                </div>
            `
        )}

        ${history.length > 0 ? `
            <span class="wf-field-label">Lịch sử đã xử lý (${history.length})</span>
            <div class="wf-clients-table-wrap">
                <table class="wf-clients-table">
                    <thead>
                        <tr>
                            <th>Approval ID</th>
                            <th>Năng lực</th>
                            <th>Trạng thái</th>
                            <th>Người duyệt</th>
                            <th>Ghi chú</th>
                            <th>Thời điểm</th>
                        </tr>
                    </thead>
                    <tbody>
                        ${history.slice(0, 30).map((a) => `
                            <tr>
                                <td class="wf-cell-mono">${esc(a.approval_id)}</td>
                                <td class="wf-cell-mono">${esc(a.capability_id)}</td>
                                <td><span class="wf-risk-badge is-${a.status === 'approved' ? 'low' : 'high'}">${esc(a.status)}</span></td>
                                <td>${esc(a.decided_by || '—')}</td>
                                <td>${esc(a.decision_note || '—')}</td>
                                <td class="wf-cell-mono">${esc(formatEpoch(a.decided_at || a.created_at))}</td>
                            </tr>
                        `).join('')}
                    </tbody>
                </table>
            </div>
        ` : ''}
    `;
}

function updateApprovalsBadgeDom() {
    const badge = rootEl?.querySelector('#wfsApprovalsCountBadge');
    if (!badge) return;
    if (state.pendingApprovalCount > 0) {
        badge.textContent = String(state.pendingApprovalCount);
        badge.hidden = false;
    } else {
        badge.textContent = '0';
        badge.hidden = true;
    }
}

// ---------------------------------------------------------------------------
// Native <dialog class="wf-modal"> Modals
// ---------------------------------------------------------------------------

function closeActiveDialog() {
    const dlg = rootEl?.querySelector('#wfsModalDialog');
    if (dlg && dlg.open) {
        dlg.close();
    }
}

function openDialogWithHtml(title, bodyHtml, onBind = null) {
    const dlg = rootEl?.querySelector('#wfsModalDialog');
    if (!dlg) return;
    dlg.innerHTML = `
        <div class="wf-modal-header">
            <h4 class="wf-modal-title">${esc(title)}</h4>
            <button type="button" class="wf-btn wf-btn--ghost wf-btn--sm" data-wfs-close-dialog aria-label="Đóng cửa sổ">✕</button>
        </div>
        <div class="wf-modal-body">${bodyHtml}</div>
    `;
    dlg.querySelector('[data-wfs-close-dialog]')?.addEventListener('click', closeActiveDialog);
    if (typeof onBind === 'function') {
        onBind(dlg);
    }
    if (!dlg.open) {
        dlg.showModal();
    }
}

function openSaveVersionModal() {
    const wf = state.currentWorkflow;
    const isEdit = Boolean(state.selectedWorkflowId && wf);
    openDialogWithHtml(
        isEdit ? `Lưu phiên bản mới (v${Number(wf.latest_version || 1) + 1})` : 'Lưu quy trình mới (v1)',
        `
            <form id="wfsSaveForm" class="wf-inspector-body">
                <div class="wf-field">
                    <label class="wf-field-label" for="wfsSaveName">Tên quy trình *</label>
                    <input type="text" id="wfsSaveName" required maxlength="160" value="${esc(wf?.name || '')}" placeholder="Ví dụ: Web AE Extract -> AI Summary" />
                </div>
                <div class="wf-field">
                    <label class="wf-field-label" for="wfsSaveDesc">Mô tả</label>
                    <textarea id="wfsSaveDesc" rows="3" placeholder="Mục đích và phạm vi tự động hóa...">${esc(wf?.description || '')}</textarea>
                </div>
                <div class="wf-field">
                    <label class="wf-field-label" for="wfsSaveNote">Ghi chú phiên bản (Change note)</label>
                    <input type="text" id="wfsSaveNote" maxlength="240" value="${esc(isEdit ? '' : 'Phiên bản đầu tiên')}" placeholder="Mô tả thay đổi ở phiên bản này..." />
                </div>
                ${!isEdit ? `
                    <label class="wf-field-hint">
                        <input type="checkbox" id="wfsSaveIsTemplate" />
                        Đánh dấu là Mẫu quy trình (Template) của dự án
                    </label>
                ` : ''}
                <div class="wf-modal-footer">
                    <button type="button" class="wf-btn wf-btn--sm" data-wfs-close-dialog>Hủy</button>
                    <button type="submit" class="wf-btn wf-btn--primary wf-btn--sm">Lưu &amp; Xuất bản</button>
                </div>
            </form>
        `,
        (dlg) => {
            dlg.querySelectorAll('[data-wfs-close-dialog]').forEach((b) => b.addEventListener('click', closeActiveDialog));
            dlg.querySelector('#wfsSaveForm')?.addEventListener('submit', async (e) => {
                e.preventDefault();
                const name = dlg.querySelector('#wfsSaveName')?.value || '';
                const description = dlg.querySelector('#wfsSaveDesc')?.value || '';
                const changeNote = dlg.querySelector('#wfsSaveNote')?.value || '';
                const isTemplate = Boolean(dlg.querySelector('#wfsSaveIsTemplate')?.checked);
                const ok = await saveWorkflowVersion({ name, description, changeNote, isTemplate });
                if (ok) closeActiveDialog();
            });
        }
    );
}

function openRunWorkflowModal() {
    if (!state.selectedWorkflowId) {
        PBWorkbench.showToast('Vui lòng lưu quy trình trước khi chạy.', 'warning');
        return;
    }
    const defaults = buildDefaultInputFromSchema(
        state.currentWorkflow?.input_schema || state.currentWorkflow?.variables_schema
    );
    const defaultJson = JSON.stringify(defaults, null, 2);

    openDialogWithHtml(
        `Chạy quy trình: ${state.currentWorkflow?.name || state.selectedWorkflowId}`,
        `
            <form id="wfsRunForm" class="wf-inspector-body">
                <p class="wf-field-hint">Nhập tham số đầu vào <code>trigger_input</code> (JSON tùy chọn). Phiên bản chạy: <strong>v${esc(state.viewingVersionNum || state.currentWorkflow?.latest_version || 1)}</strong>.</p>
                <div class="wf-field">
                    <label class="wf-field-label" for="wfsRunInputJson">Trigger Input (JSON)</label>
                    <textarea id="wfsRunInputJson" rows="8">${esc(defaultJson)}</textarea>
                </div>
                <div class="wf-modal-footer">
                    <button type="button" class="wf-btn wf-btn--sm" data-wfs-close-dialog>Hủy</button>
                    <button type="submit" class="wf-btn wf-btn--success wf-btn--sm">Chạy ngay (Run)</button>
                </div>
            </form>
        `,
        (dlg) => {
            dlg.querySelectorAll('[data-wfs-close-dialog]').forEach((b) => b.addEventListener('click', closeActiveDialog));
            dlg.querySelector('#wfsRunForm')?.addEventListener('submit', async (e) => {
                e.preventDefault();
                const raw = (dlg.querySelector('#wfsRunInputJson')?.value || '').trim();
                let parsed = {};
                if (raw) {
                    try {
                        parsed = JSON.parse(raw);
                        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
                            throw new Error('trigger_input phải là JSON object.');
                        }
                    } catch (err) {
                        PBWorkbench.showToast(`JSON không hợp lệ: ${err?.message || ''}`, 'error');
                        return;
                    }
                }
                const ok = await triggerWorkflowRun(parsed);
                if (ok) closeActiveDialog();
            });
        }
    );
}

function openEnrollTokenModal() {
    openDialogWithHtml(
        'Tạo mã đăng ký Client Runner (1 lần)',
        `
            <form id="wfsEnrollForm" class="wf-inspector-body">
                <p class="wf-field-hint">Mã <code>pb_enr_*</code> chỉ dùng được <strong>1 lần duy nhất</strong> cho dự án <code>${esc(state.projectId)}</code>. Sau khi đăng ký, máy sẽ ở trạng thái <code>pending_approval</code> cho đến khi Admin/PM phê duyệt.</p>
                <div class="wf-field">
                    <label class="wf-field-label" for="wfsEnrollTtl">Thời hạn mã (TTL)</label>
                    <select id="wfsEnrollTtl" class="wf-select">
                        <option value="900" selected>15 phút (Khuyên dùng)</option>
                        <option value="1800">30 phút</option>
                        <option value="3600">60 phút</option>
                    </select>
                </div>
                <div class="wf-modal-footer">
                    <button type="button" class="wf-btn wf-btn--sm" data-wfs-close-dialog>Đóng</button>
                    <button type="submit" class="wf-btn wf-btn--primary wf-btn--sm">Tạo mã pb_enr_*</button>
                </div>
            </form>
            <div id="wfsEnrollResultBox" class="wf-inspector-body"></div>
        `,
        (dlg) => {
            dlg.querySelectorAll('[data-wfs-close-dialog]').forEach((b) => b.addEventListener('click', closeActiveDialog));
            dlg.querySelector('#wfsEnrollForm')?.addEventListener('submit', async (e) => {
                e.preventDefault();
                const ttl = Number(dlg.querySelector('#wfsEnrollTtl')?.value || 900);
                const minted = await mintEnrollmentToken(ttl);
                if (!minted) return;
                const resultBox = dlg.querySelector('#wfsEnrollResultBox');
                if (!resultBox) return;

                const origin = typeof window !== 'undefined' ? window.location.origin : '';
                const cliCmd = `$env:PB_RUNNER_ENROLLMENT_TOKEN="${minted.enrollment_token}"; python -m pb_runner.runner --server-url "${origin}" --enroll`;

                resultBox.innerHTML = `
                    <div class="wf-field">
                        <span class="wf-field-label">Mã đăng ký 1 lần (hết hạn lúc ${esc(formatEpoch(minted.expires_at))})</span>
                        <pre class="wf-run-logs">${esc(minted.enrollment_token)}</pre>
                        <div class="wf-topbar-actions">
                            <button type="button" class="wf-btn wf-btn--primary wf-btn--sm" id="wfsCopyEnrollTokenBtn">Sao chép mã</button>
                            <button type="button" class="wf-btn wf-btn--sm" id="wfsCopyEnrollCmdBtn">Sao chép lệnh CLI</button>
                        </div>
                        <span class="wf-field-hint"><code>${esc(cliCmd)}</code></span>
                    </div>
                `;
                resultBox.querySelector('#wfsCopyEnrollTokenBtn')?.addEventListener('click', async () => {
                    const copied = await copyTextSafe(minted.enrollment_token, dlg);
                    PBWorkbench.showToast(copied ? 'Đã sao chép mã đăng ký.' : 'Không thể tự động sao chép.', copied ? 'success' : 'warning');
                });
                resultBox.querySelector('#wfsCopyEnrollCmdBtn')?.addEventListener('click', async () => {
                    const copied = await copyTextSafe(cliCmd, dlg);
                    PBWorkbench.showToast(copied ? 'Đã sao chép lệnh enroll.' : 'Không thể tự động sao chép.', copied ? 'success' : 'warning');
                });
            });
        }
    );
}

function openClientPolicyModal(clientId, mode = 'approve') {
    const client = state.clients.find((c) => c.client_id === clientId);
    if (!client) return;
    const initProjects = (Array.isArray(client.allowed_projects) && client.allowed_projects.length > 0)
        ? client.allowed_projects.join(', ')
        : state.projectId;
    const initPrefixes = Array.isArray(client.allowed_url_prefixes)
        ? client.allowed_url_prefixes.join('\n')
        : '';

    openDialogWithHtml(
        mode === 'approve' ? `Phê duyệt Client Runner: ${clientId}` : `Cập nhật chính sách: ${clientId}`,
        `
            <form id="wfsClientPolicyForm" class="wf-inspector-body">
                <div class="wf-field">
                    <label class="wf-field-label" for="wfsPolicyProjects">Allowed Projects (phân tách bằng dấu phẩy) *</label>
                    <input type="text" id="wfsPolicyProjects" required value="${esc(initProjects)}" />
                </div>
                <div class="wf-field">
                    <label class="wf-field-label" for="wfsPolicyPrefixes">Allowed URL Prefixes (mỗi dòng 1 prefix)</label>
                    <textarea id="wfsPolicyPrefixes" rows="5" placeholder="ae-dev.internal.local/">${esc(initPrefixes)}</textarea>
                    <span class="wf-field-hint">Chặn loopback/metadata SSRF; chỉ cấp Scoped Task Lease cho URL thuộc danh sách này.</span>
                </div>
                <div class="wf-modal-footer">
                    <button type="button" class="wf-btn wf-btn--sm" data-wfs-close-dialog>Hủy</button>
                    <button type="submit" class="wf-btn wf-btn--primary wf-btn--sm">${mode === 'approve' ? 'Phê duyệt Client' : 'Lưu chính sách'}</button>
                </div>
            </form>
        `,
        (dlg) => {
            dlg.querySelectorAll('[data-wfs-close-dialog]').forEach((b) => b.addEventListener('click', closeActiveDialog));
            dlg.querySelector('#wfsClientPolicyForm')?.addEventListener('submit', async (e) => {
                e.preventDefault();
                const projects = (dlg.querySelector('#wfsPolicyProjects')?.value || '')
                    .split(/[,\n]/)
                    .map((s) => s.trim())
                    .filter(Boolean);
                const prefixes = (dlg.querySelector('#wfsPolicyPrefixes')?.value || '')
                    .split('\n')
                    .map((s) => s.trim())
                    .filter(Boolean);
                if (projects.length === 0) {
                    PBWorkbench.showToast('Cần ít nhất 1 project_id được phép.', 'warning');
                    return;
                }
                const ok = mode === 'approve'
                    ? await approveClientRunner(clientId, projects, prefixes)
                    : await patchClientPolicy(clientId, projects, prefixes);
                if (ok) closeActiveDialog();
            });
        }
    );
}

function openRejectApprovalModal(approvalId) {
    openDialogWithHtml(
        `Từ chối phê duyệt (${approvalId})`,
        `
            <form id="wfsRejectForm" class="wf-inspector-body">
                <div class="wf-field">
                    <label class="wf-field-label" for="wfsRejectComment">Lý do từ chối (bắt buộc) *</label>
                    <textarea id="wfsRejectComment" rows="4" required placeholder="Ghi rõ lý do từ chối để lưu nhật ký kiểm toán..."></textarea>
                </div>
                <div class="wf-modal-footer">
                    <button type="button" class="wf-btn wf-btn--sm" data-wfs-close-dialog>Hủy</button>
                    <button type="submit" class="wf-btn wf-btn--danger wf-btn--sm">Xác nhận Từ chối</button>
                </div>
            </form>
        `,
        (dlg) => {
            dlg.querySelectorAll('[data-wfs-close-dialog]').forEach((b) => b.addEventListener('click', closeActiveDialog));
            dlg.querySelector('#wfsRejectForm')?.addEventListener('submit', async (e) => {
                e.preventDefault();
                const comment = dlg.querySelector('#wfsRejectComment')?.value || '';
                const ok = await decideApproval(approvalId, 'rejected', comment);
                if (ok) closeActiveDialog();
            });
        }
    );
}

async function openArtifactLightbox(artifact) {
    const aid = typeof artifact === 'string' ? artifact : (artifact?.artifact_id || artifact?.id);
    const fname = typeof artifact === 'object' ? (artifact.filename || artifact.name || aid) : aid;
    if (!aid) return;

    openDialogWithHtml(
        `Xem trước Artifact: ${fname}`,
        `<div id="wfsLightboxBody" class="wf-artifact-preview">Đang tải ảnh bảo mật qua Bearer/Cookie...</div>`,
        async (dlg) => {
            try {
                const rec = await fetchArtifactBlobRecord(aid, state.projectId);
                const body = dlg.querySelector('#wfsLightboxBody');
                if (!body || !dlg.open) return;
                body.textContent = '';
                const img = document.createElement('img');
                img.src = rec.blobUrl;
                img.alt = String(fname || 'Artifact preview');
                body.appendChild(img);

                const footer = document.createElement('div');
                footer.className = 'wf-modal-footer';
                const dlBtn = document.createElement('button');
                dlBtn.type = 'button';
                dlBtn.className = 'wf-btn wf-btn--primary wf-btn--sm';
                dlBtn.textContent = 'Tải xuống file gốc';
                dlBtn.addEventListener('click', () => downloadArtifactSafe(typeof artifact === 'object' ? artifact : { artifact_id: aid, filename: fname }));
                footer.appendChild(dlBtn);
                body.appendChild(footer);
            } catch (err) {
                const body = dlg.querySelector('#wfsLightboxBody');
                if (body) body.textContent = err?.message || 'Không thể tải ảnh artifact.';
            }
        }
    );
}

// ---------------------------------------------------------------------------
// Main Render & Event Wiring
// ---------------------------------------------------------------------------

function render() {
    if (!rootEl) return;
    const perms = resolvePermissions();

    if (perms.isPortalOnly) {
        destroyCanvasInstance();
        destroyInspectorCleanup();
        destroyApprovalsCleanup();
        rootEl.innerHTML = `
            <div class="wf-studio-shell">
                <div class="wf-topbar">
                    <span class="wf-risk-badge is-high">Bị hạn chế</span>
                    <span>Tài khoản Client Portal không có quyền truy cập Workflow Studio.</span>
                </div>
            </div>
        `;
        return;
    }

    const activeRunIsLive = state.activeRun && ACTIVE_RUN_STATUSES.has(state.activeRun.status);
    const verLabel = state.currentWorkflow
        ? `v${state.viewingVersionNum || state.currentWorkflow.latest_version || 1}`
        : 'Draft';

    rootEl.innerHTML = `
        <div class="wf-studio-shell">
            <header class="wf-topbar">
                <div class="wf-topbar-title">
                    <h2 class="wf-topbar-heading">Workflow Studio</h2>
                    <span class="wf-version-badge" title="Dự án hiện tại">${esc(state.projectId)}</span>
                    <select id="wfsWorkflowSelect" class="wf-select" aria-label="Chọn quy trình">
                        <option value="">-- Bản nháp mới --</option>
                        ${state.workflows.map((w) => `
                            <option value="${esc(w.workflow_id)}" ${w.workflow_id === state.selectedWorkflowId ? 'selected' : ''}>
                                ${esc(w.name)} (v${esc(w.latest_version || 1)})${w.is_template ? ' [Mẫu]' : ''}
                            </option>
                        `).join('')}
                    </select>
                    ${state.versions.length > 0 ? `
                        <select id="wfsVersionSelect" class="wf-select" aria-label="Chọn phiên bản quy trình">
                            ${state.versions.map((v) => {
                                const num = Number(v.version_num ?? v.version);
                                const isLatest = num === Number(state.currentWorkflow?.latest_version || 1);
                                return `
                                    <option value="${esc(num)}" ${num === Number(state.viewingVersionNum) ? 'selected' : ''}>
                                        v${esc(num)}${isLatest ? ' (Mới nhất)' : ''}
                                    </option>
                                `;
                            }).join('')}
                        </select>
                    ` : ''}
                    <span id="wfsVersionStatusBadge" class="wf-version-badge ${state.dirty ? 'is-dirty' : ''}">${esc(state.dirty ? `${verLabel} · Chưa lưu` : verLabel)}</span>
                </div>

                <nav class="wf-subview-pills" role="tablist" aria-label="Các phân hệ Workflow Studio">
                    <button type="button" role="tab" aria-selected="${state.activeView === 'canvas'}"
                        class="wf-pill ${state.activeView === 'canvas' ? 'is-active' : ''}"
                        data-wfs-view="canvas">
                        Canvas (Thiết kế)
                    </button>
                    <button type="button" role="tab" aria-selected="${state.activeView === 'runs'}"
                        class="wf-pill ${state.activeView === 'runs' ? 'is-active' : ''}"
                        data-wfs-view="runs">
                        Lịch sử chạy (Runs)
                    </button>
                    <button type="button" role="tab" aria-selected="${state.activeView === 'clients'}"
                        class="wf-pill ${state.activeView === 'clients' ? 'is-active' : ''}"
                        data-wfs-view="clients">
                        Clients &amp; Năng lực
                    </button>
                    <button type="button" role="tab" aria-selected="${state.activeView === 'templates'}"
                        class="wf-pill ${state.activeView === 'templates' ? 'is-active' : ''}"
                        data-wfs-view="templates">
                        Mẫu quy trình (Templates)
                    </button>
                    ${perms.canApprove ? `
                        <button type="button" role="tab" aria-selected="${state.activeView === 'approvals'}"
                            class="wf-pill ${state.activeView === 'approvals' ? 'is-active' : ''}"
                            data-wfs-view="approvals">
                            Phê duyệt
                            <span id="wfsApprovalsCountBadge" class="wf-version-badge" ${state.pendingApprovalCount > 0 ? '' : 'hidden'}>${esc(state.pendingApprovalCount)}</span>
                        </button>
                    ` : ''}
                </nav>

                <div class="wf-topbar-actions">
                    ${perms.canDesign ? `
                        <button type="button" class="wf-btn wf-btn--sm" data-wfs-action="new-workflow">
                            + Quy trình mới
                        </button>
                        <button type="button" class="wf-btn wf-btn--primary wf-btn--sm" data-wfs-action="open-save-modal" ${state.saving || isViewingOlderVersion() ? 'disabled' : ''}>
                            Lưu phiên bản mới
                        </button>
                    ` : ''}
                    ${perms.canRun ? `
                        <button type="button" class="wf-btn wf-btn--success wf-btn--sm" data-wfs-action="open-run-modal" ${!state.selectedWorkflowId ? 'disabled' : ''}>
                            Chạy ngay (Run)
                        </button>
                    ` : ''}
                    ${activeRunIsLive && perms.canKill ? `
                        <button type="button" class="wf-btn wf-btn--danger wf-btn--sm" data-wfs-kill-run="${esc(state.activeRun.run_id)}">
                            Dừng khẩn cấp (Kill Run)
                        </button>
                    ` : ''}
                </div>
            </header>

            ${perms.readOnly ? `
                <div class="wf-topbar">
                    <span class="wf-risk-badge is-low">Chỉ xem</span>
                    <span class="wf-field-hint">Vai trò hiện tại chỉ có quyền xem quy trình và theo dõi lịch sử chạy. Chỉnh sửa/chạy yêu cầu quyền <code>workflow:design</code> / <code>workflow:run</code>.</span>
                </div>
            ` : ''}

            <div id="wfsRunBannerSlot" data-wfs-span-full="1">${renderLiveRunBannerHtml()}</div>

            ${state.activeView === 'canvas' ? renderCanvasSubViewHtml(perms) : ''}
            ${state.activeView === 'runs' ? renderRunsSubViewHtml(perms) : ''}
            ${state.activeView === 'clients' ? renderClientsSubViewHtml(perms) : ''}
            ${state.activeView === 'templates' ? renderTemplatesSubViewHtml(perms) : ''}
            ${state.activeView === 'approvals' ? renderApprovalsSubViewHtml(perms) : ''}

            <dialog id="wfsModalDialog" class="wf-modal"></dialog>
        </div>
    `;

    // Span full 3-column grid for banner slot & full-width sub-views via DOM style (zero inline style attr)
    rootEl.querySelectorAll('[data-wfs-span-full="1"]').forEach((el) => {
        el.style.gridColumn = '1 / -1';
    });

    bindViewDynamicHandlers();

    if (state.activeView === 'canvas') {
        destroyApprovalsCleanup();
        mountCanvasIntoDom();
        renderInspectorArea();
    } else {
        destroyCanvasInstance();
        destroyInspectorCleanup();
        if (state.activeView === 'approvals') {
            mountApprovalsIntoDom();
        } else {
            destroyApprovalsCleanup();
        }
    }
}

function findArtifactById(artifactId) {
    for (const step of Object.values(state.stepDetailsByNode || {})) {
        for (const art of step?.artifacts || []) {
            if (String(art.artifact_id || art.id) === String(artifactId)) {
                return art;
            }
        }
    }
    return { artifact_id: artifactId, filename: artifactId };
}

function bindPaletteSearchHandler() {
    rootEl?.querySelector('#wfsPaletteSearch')?.addEventListener('input', (e) => {
        state.paletteSearch = e.target.value || '';
        const palette = rootEl?.querySelector('.wf-palette');
        if (!palette) return;
        const perms = resolvePermissions();
        const readOnly = perms.readOnly || isViewingOlderVersion();
        const tmp = document.createElement('div');
        tmp.innerHTML = renderPalettePaneHtml(readOnly);
        const nextPalette = tmp.firstElementChild;
        if (nextPalette) {
            palette.replaceWith(nextPalette);
            const nextInput = rootEl.querySelector('#wfsPaletteSearch');
            if (nextInput) {
                nextInput.focus();
                const len = nextInput.value.length;
                nextInput.setSelectionRange(len, len);
            }
            bindPaletteDragHandlers();
            bindPaletteSearchHandler();
        }
    });
}

function bindPaletteDragHandlers() {
    if (!rootEl) return;
    const allCaps = [...SYNTHETIC_CONTROL_CAPABILITIES, ...(state.capabilities || [])];
    rootEl.querySelectorAll('.wf-palette-item[draggable="true"]').forEach((item) => {
        if (item.dataset.wfsDragBound === '1') return;
        item.dataset.wfsDragBound = '1';
        item.addEventListener('dragstart', (e) => {
            const capId = item.getAttribute('data-wfs-cap-id') || '';
            const cap = allCaps.find((c) => c.capability_id === capId);
            if (!cap || !e.dataTransfer) return;
            const serialized = JSON.stringify(cap);
            // Exact MIME type expected by workflow_canvas.js handleDrop()
            e.dataTransfer.setData('application/x-pb-capability', serialized);
            e.dataTransfer.setData('text/plain', serialized);
            e.dataTransfer.effectAllowed = 'copy';
            item.classList.add('is-dragging');
        });
        item.addEventListener('dragend', () => {
            item.classList.remove('is-dragging');
        });
    });
}

function bindViewDynamicHandlers() {
    if (!rootEl) return;

    rootEl.querySelector('#wfsWorkflowSelect')?.addEventListener('change', (e) => {
        const val = e.target.value;
        if (!val) startNewWorkflowDraft();
        else selectWorkflow(val);
    });

    rootEl.querySelector('#wfsVersionSelect')?.addEventListener('change', (e) => {
        selectWorkflowVersion(Number(e.target.value));
    });

    rootEl.querySelector('#wfsRunsStatusFilter')?.addEventListener('change', async (e) => {
        state.runsFilterStatus = e.target.value || 'all';
        await loadRuns();
        render();
    });

    rootEl.querySelector('#wfsRunsWfOnly')?.addEventListener('change', async (e) => {
        state.runsFilterWorkflowOnly = Boolean(e.target.checked);
        await loadRuns();
        render();
    });

    bindPaletteSearchHandler();
    bindPaletteDragHandlers();
}

function ensureDelegatedClickHandler() {
    if (!rootEl || rootEl.dataset.wfsClickBound === '1') return;
    rootEl.dataset.wfsClickBound = '1';

    rootEl.addEventListener('click', async (e) => {
        const target = e.target.closest('button, [data-wfs-select-node]');
        if (!target || !rootEl.contains(target)) return;

        const viewName = target.getAttribute('data-wfs-view');
        if (viewName) {
            state.activeView = viewName;
            render();
            if (viewName === 'runs') {
                await loadRuns();
                render();
            } else if (viewName === 'clients') {
                await loadClients();
                render();
            }
            return;
        }

        const addCapId = target.getAttribute('data-wfs-add-cap');
        if (addCapId) {
            const perms = resolvePermissions();
            if (perms.readOnly || isViewingOlderVersion()) return;
            const cap = resolveCapabilityFromPayload(addCapId);
            if (cap) {
                canvasAddNode(createNodeFromCapability(cap));
                PBWorkbench.showToast(`Đã thêm bước "${cap.display_name || cap.title || addCapId}".`, 'info', 2000);
            }
            return;
        }

        const selectNodeId = target.getAttribute('data-wfs-select-node');
        if (selectNodeId) {
            state.selectedNodeId = selectNodeId;
            renderCanvasFallback();
            renderInspectorArea();
            return;
        }

        const deleteNodeId = target.getAttribute('data-wfs-delete-node');
        if (deleteNodeId) {
            canvasDeleteNode(deleteNodeId);
            return;
        }

        const canvasCmd = target.getAttribute('data-wfs-canvas-cmd');
        if (canvasCmd && canvasInstance) {
            if (canvasCmd === 'undo' && typeof canvasInstance.undo === 'function') canvasInstance.undo();
            else if (canvasCmd === 'redo' && typeof canvasInstance.redo === 'function') canvasInstance.redo();
            else if (canvasCmd === 'zoomIn' && typeof canvasInstance.zoomIn === 'function') canvasInstance.zoomIn();
            else if (canvasCmd === 'zoomOut' && typeof canvasInstance.zoomOut === 'function') canvasInstance.zoomOut();
            else if (canvasCmd === 'fit' && typeof canvasInstance.fitView === 'function') canvasInstance.fitView();
            else if (canvasCmd === 'autoLayout' && typeof canvasInstance.autoLayout === 'function') canvasInstance.autoLayout();
            return;
        }

        const selectVer = target.getAttribute('data-wfs-select-version');
        if (selectVer) {
            selectWorkflowVersion(Number(selectVer));
            return;
        }

        const watchRunId = target.getAttribute('data-wfs-watch-run');
        if (watchRunId) {
            await attachRunMonitor(watchRunId, { switchToCanvas: true });
            return;
        }

        const killRunId = target.getAttribute('data-wfs-kill-run');
        if (killRunId) {
            await killWorkflowRun(killRunId);
            return;
        }

        const approveClientId = target.getAttribute('data-wfs-approve-client');
        if (approveClientId) {
            openClientPolicyModal(approveClientId, 'approve');
            return;
        }

        const policyClientId = target.getAttribute('data-wfs-policy-client');
        if (policyClientId) {
            openClientPolicyModal(policyClientId, 'policy');
            return;
        }

        const revokeClientId = target.getAttribute('data-wfs-revoke-client');
        if (revokeClientId) {
            await revokeClientRunner(revokeClientId);
            return;
        }

        const builtinTplId = target.getAttribute('data-wfs-clone-builtin');
        if (builtinTplId) {
            await cloneBuiltinTemplate(builtinTplId);
            return;
        }

        const projectTplWfId = target.getAttribute('data-wfs-clone-project-tpl');
        if (projectTplWfId) {
            await cloneProjectTemplateWorkflow(projectTplWfId);
            return;
        }

        const openWfId = target.getAttribute('data-wfs-open-wf');
        if (openWfId) {
            state.activeView = 'canvas';
            await selectWorkflow(openWfId);
            return;
        }

        const approveId = target.getAttribute('data-wfs-approve-id');
        if (approveId) {
            await decideApproval(approveId, 'approved', 'Approved via Workflow Studio');
            return;
        }

        const openRejectId = target.getAttribute('data-wfs-open-reject-id');
        if (openRejectId) {
            openRejectApprovalModal(openRejectId);
            return;
        }

        const previewArtId = target.getAttribute('data-wfs-preview-artifact');
        if (previewArtId) {
            await openArtifactLightbox(findArtifactById(previewArtId));
            return;
        }

        const downloadArtId = target.getAttribute('data-wfs-download-artifact');
        if (downloadArtId) {
            await downloadArtifactSafe(findArtifactById(downloadArtId));
            return;
        }

        const action = target.getAttribute('data-wfs-action');
        if (!action) return;

        if (action === 'new-workflow') {
            startNewWorkflowDraft();
        } else if (action === 'open-save-modal') {
            openSaveVersionModal();
        } else if (action === 'open-run-modal') {
            openRunWorkflowModal();
        } else if (action === 'open-enroll-modal') {
            openEnrollTokenModal();
        } else if (action === 'republish-version') {
            await republishSelectedVersion();
        } else if (action === 'toggle-diff') {
            state.showVersionDiff = !state.showVersionDiff;
            render();
        } else if (action === 'clear-run-monitor') {
            clearRunMonitor();
        } else if (action === 'refresh-caps') {
            await loadCapabilities();
            render();
        } else if (action === 'refresh-runs') {
            await loadRuns();
            render();
        } else if (action === 'refresh-clients') {
            await loadClients();
            render();
        } else if (action === 'refresh-approvals') {
            await loadApprovals();
            render();
        }
    });
}

// ---------------------------------------------------------------------------
// Standard PBWorkbench Module Lifecycle
// ---------------------------------------------------------------------------

function resolveMountTarget(container) {
    if (!container) return document.getElementById(TAB_ID);
    const inner = container.querySelector('#workflowStudioRoot') || container.querySelector('[data-workflow-studio-root]');
    return inner || container;
}

function applyContextSnapshot(ctxInput = null) {
    const ctx = (ctxInput && ctxInput.projectId)
        ? ctxInput
        : (ctxInput?.context || (typeof PBWorkbench.getContext === 'function' ? PBWorkbench.getContext() : {}));
    const nextProj = String(ctx?.projectId || 'default').trim() || 'default';
    const projChanged = nextProj !== state.projectId;
    if (projChanged) {
        stopRunSseStream();
        revokeAllArtifactBlobs();
        state.projectId = nextProj;
        state.selectedWorkflowId = '';
        state.currentWorkflow = null;
        state.versions = [];
        state.viewingVersionNum = null;
        state.dag = createStarterDag();
        state.dirty = false;
        state.selectedNodeId = null;
        state.selectedEdgeKey = null;
        state.activeRun = null;
        state.stepStatuses = {};
        state.stepDetailsByNode = {};
        state.runFeed = [];
    }
    return projChanged;
}

function ensureSubscribersBound() {
    if (subscribersBound) return;
    subscribersBound = true;

    if (typeof PBWorkbench.subscribeContext === 'function') {
        PBWorkbench.subscribeContext((ctx) => {
            const changed = applyContextSnapshot(ctx);
            const tabEl = hostTabEl || document.getElementById(TAB_ID);
            if (changed && mounted && tabEl && tabEl.classList.contains('active')) {
                refreshAllStudioData().then(() => render());
            }
        });
    }

    if (typeof PBWorkbench.subscribeAccount === 'function') {
        PBWorkbench.subscribeAccount(() => {
            const tabEl = hostTabEl || document.getElementById(TAB_ID);
            if (mounted && tabEl && tabEl.classList.contains('active')) {
                render();
            }
        });
    }

    if (typeof window !== 'undefined') {
        window.addEventListener('beforeunload', () => {
            destroyApprovalsCleanup();
            stopRunSseStream();
            revokeAllArtifactBlobs();
        });
    }
}

async function refreshAllStudioData() {
    const perms = resolvePermissions();
    if (perms.isPortalOnly) return;

    const tasks = [
        loadCapabilities(),
        loadWorkflows({ preserveSelection: true }),
        loadRuns(),
    ];
    if (perms.canManageClients || state.activeView === 'clients') {
        tasks.push(loadClients());
    }
    if (perms.canApprove) {
        tasks.push(loadApprovals());
    }
    await Promise.allSettled(tasks);
}

export async function mount(container, ctx = {}) {
    hostTabEl = container?.id === TAB_ID
        ? container
        : (document.getElementById(TAB_ID) || container);
    rootEl = resolveMountTarget(container);
    if (!rootEl) return;

    ensureSubscribersBound();
    ensureDelegatedClickHandler();
    applyContextSnapshot(ctx);
    await ensureStudioDeps();

    mounted = true;
    render();
}

export async function activate(container, ctx = {}) {
    if (!mounted || !rootEl) {
        await mount(container, ctx);
    } else {
        applyContextSnapshot(ctx);
        await ensureStudioDeps();
    }

    const sp = ctx?.searchParams
        || (typeof window !== 'undefined' ? new URLSearchParams(window.location.search) : null);
    const viewParam = String(sp?.get('view') || '').trim().toLowerCase();
    const perms = resolvePermissions();
    if (['canvas', 'runs', 'clients', 'templates'].includes(viewParam)) {
        state.activeView = viewParam;
    } else if (viewParam === 'approvals' && perms.canApprove) {
        state.activeView = 'approvals';
    }

    const runParam = String(sp?.get('run_id') || '').trim();
    const wfParam = String(sp?.get('workflow_id') || '').trim();

    render();
    await refreshAllStudioData();

    if (wfParam && wfParam !== state.selectedWorkflowId) {
        await selectWorkflow(wfParam, { keepRun: false, silentRender: true });
    }
    render();

    if (runParam) {
        await attachRunMonitor(runParam, { switchToCanvas: state.activeView === 'canvas' });
    }
}

export function deactivate() {
    destroyApprovalsCleanup();
    destroyCanvasInstance();
    destroyInspectorCleanup();
    stopRunSseStream();
    revokeAllArtifactBlobs();
    closeActiveDialog();
}

export function unmount() {
    deactivate();
    mounted = false;
    if (rootEl) {
        try { rootEl.innerHTML = ''; } catch (_) { /* noop */ }
    }
}

export async function init({ container, context } = {}) {
    await mount(container, { context });
}

export async function onActivate(payload = {}) {
    await activate(payload.container || document.getElementById(TAB_ID), payload);
}

export function onDeactivate() {
    deactivate();
}

PBWorkbench.registerTabHooks(TAB_ID, onActivate);

export default {
    mount,
    unmount,
    activate,
    deactivate,
    init,
    onActivate,
    onDeactivate,
    registerApprovalsMountHook,
};
