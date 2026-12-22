/**
 * ProjectBrain — Air-Gap Vanilla ESM Workflow DAG Canvas (Phase 3 / P3-01)
 *
 * 100% Zero-CDN, zero external dependencies.
 * Renders draggable DOM nodes + smooth 60fps SVG cubic-bezier edges using
 * Pointer Events, pan/zoom CSS transforms, bounded 30-step undo/redo,
 * deterministic Kahn topological left-to-right auto-layout, and live
 * in-place run status rings without resetting pan/zoom.
 *
 * Strict XSS safety: all user-controlled labels, IDs, and branch text are
 * rendered via `textContent` / `esc()`. Zero external URLs.
 */

const MAX_DAG_NODES = 100;
const MAX_DAG_EDGES = 250;
const MAX_FANOUT_PER_NODE = 16;
const MAX_UNDO_STEPS = 30;

const MIN_ZOOM = 0.4;
const MAX_ZOOM = 1.8;
const ZOOM_BUTTON_FACTOR = 1.18;
const WHEEL_ZOOM_STEP = 1.09;

const DEFAULT_NODE_WIDTH = 220;
const DEFAULT_NODE_HEIGHT = 86;
const LAYER_X_STEP = 280;
const LAYER_X_OFFSET = 40;
const ROW_Y_STEP = 140;
const ROW_Y_OFFSET = 40;

const NODE_ID_RE = /^[a-zA-Z0-9_-]{1,64}$/;
const UNDO_COALESCE_MS = 600;

const VALID_NODE_TYPES = new Set([
    'trigger',
    'server_action',
    'client_action',
    'ai_kb',
    'condition',
    'switch',
    'parallel',
    'join',
    'loop',
    'approval',
    'sink',
]);

const VALID_STEP_STATUSES = [
    'pending',
    'waiting_approval',
    'leased',
    'running',
    'done',
    'failed',
    'killed',
    'skipped',
];

const VALID_STEP_STATUS_SET = new Set(VALID_STEP_STATUSES);

const NODE_TYPE_META = {
    trigger: { badge: 'Trigger', icon: '▶' },
    server_action: { badge: 'Server', icon: '⚙' },
    client_action: { badge: 'Client', icon: '⌅' },
    ai_kb: { badge: 'AI / KB', icon: '✦' },
    condition: { badge: 'If', icon: '◇' },
    switch: { badge: 'Switch', icon: '⎇' },
    parallel: { badge: 'Parallel', icon: '⫘' },
    join: { badge: 'Join', icon: '⫗' },
    loop: { badge: 'Loop', icon: '↻' },
    approval: { badge: 'Approval', icon: '⚑' },
    sink: { badge: 'End', icon: '■' },
};

const STATUS_LABELS = {
    pending: 'Pending',
    waiting_approval: 'Waiting Approval',
    leased: 'Leased',
    running: 'Running',
    done: 'Done',
    failed: 'Failed',
    killed: 'Killed',
    skipped: 'Skipped',
};

let _canvasInstanceSeq = 0;

/**
 * Escape HTML-sensitive characters for strict XSS defense.
 * @param {unknown} value
 * @returns {string}
 */
export function esc(value) {
    return String(value == null ? '' : value)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
}

/**
 * Obtain canonical SVG namespace from the browser's HTML5 parser without
 * embedding any scheme URL literal in source code.
 * @returns {string}
 */
function resolveSvgNamespace() {
    if (typeof document === 'undefined') {
        return '';
    }
    const probe = document.createElement('div');
    probe.innerHTML = '<svg></svg>';
    const svg = probe.firstElementChild;
    return (svg && svg.namespaceURI) || '';
}

function createSvgEl(svgNs, tag, attrs = null) {
    const el = svgNs
        ? document.createElementNS(svgNs, tag)
        : document.createElement(tag);
    if (attrs) {
        for (const [key, val] of Object.entries(attrs)) {
            if (val !== undefined && val !== null) {
                el.setAttribute(key, String(val));
            }
        }
    }
    return el;
}

function clamp(val, min, max) {
    return Math.min(max, Math.max(min, val));
}

function isPlainObject(val) {
    return val !== null && typeof val === 'object' && !Array.isArray(val);
}

function deepClone(val) {
    if (val === null || val === undefined || typeof val !== 'object') {
        return val;
    }
    if (Array.isArray(val)) {
        return val.map(deepClone);
    }
    const out = {};
    for (const [k, v] of Object.entries(val)) {
        if (k === '__proto__' || k === 'constructor' || k === 'prototype') {
            continue;
        }
        out[k] = deepClone(v);
    }
    return out;
}

/**
 * Canonical deterministic edge key (`from->to`).
 * @param {string} from
 * @param {string} to
 * @returns {string}
 */
export function makeEdgeKey(from, to) {
    return `${String(from)}->${String(to)}`;
}

function inferNodeType(spec) {
    const rawType = typeof spec?.node_type === 'string'
        ? spec.node_type.trim()
        : (typeof spec?.type === 'string' ? spec.type.trim() : '');
    if (VALID_NODE_TYPES.has(rawType)) {
        return rawType;
    }
    const cap = typeof spec?.capability_id === 'string' ? spec.capability_id.trim() : '';
    if (cap === 'logic.condition') return 'condition';
    if (cap === 'logic.switch') return 'switch';
    if (cap === 'logic.parallel') return 'parallel';
    if (cap === 'logic.join') return 'join';
    if (cap === 'logic.loop') return 'loop';
    if (cap === 'gate.human_approval') return 'approval';
    if (cap.startsWith('server.kb.') || cap.startsWith('server.ai.')) return 'ai_kb';
    if (cap.startsWith('server.')) return 'server_action';
    if (cap) return 'client_action';
    return 'server_action';
}

function sanitizeNodeIdBase(rawBase) {
    const cleaned = String(rawBase || '')
        .trim()
        .replace(/[^a-zA-Z0-9_-]+/g, '_')
        .replace(/^_+|_+$/g, '');
    return (cleaned || 'step').slice(0, 56);
}

function generateUniqueNodeId(preferred, existingIds) {
    const trimmed = typeof preferred === 'string' ? preferred.trim() : '';
    if (trimmed && NODE_ID_RE.test(trimmed) && !existingIds.has(trimmed)) {
        return trimmed;
    }
    const base = sanitizeNodeIdBase(trimmed);
    if (NODE_ID_RE.test(base) && !existingIds.has(base)) {
        return base;
    }
    let idx = 2;
    while (idx < 10000) {
        const suffix = `_${idx}`;
        const candidate = `${base.slice(0, 64 - suffix.length)}${suffix}`;
        if (!existingIds.has(candidate)) {
            return candidate;
        }
        idx += 1;
    }
    return `step_${Date.now().toString(36)}`;
}

function hasValidPosition(pos) {
    return (
        isPlainObject(pos) &&
        Number.isFinite(Number(pos.x)) &&
        Number.isFinite(Number(pos.y))
    );
}

function normalizeConditionBranch(rawEdge) {
    const candidates = [
        rawEdge?.condition_branch,
        rawEdge?.condition,
        rawEdge?.branch,
        rawEdge?.case,
        rawEdge?.label,
    ];
    for (const c of candidates) {
        if (c !== undefined && c !== null) {
            const s = String(c).trim();
            if (s !== '') return s;
        }
    }
    return null;
}

/**
 * Deterministic Kahn topological left-to-right layered layout.
 * Computes `x = layer * 280 + 40`, `y = row * 140 + 40`.
 *
 * @param {Array<{node_id: string}>} nodes
 * @param {Array<{from: string, to: string}>} edges
 * @returns {Map<string, {x: number, y: number}>}
 */
export function computeKahnLayout(nodes, edges) {
    const positions = new Map();
    if (!Array.isArray(nodes) || nodes.length === 0) {
        return positions;
    }

    const nodeOrder = [];
    const nodeSet = new Set();
    for (const n of nodes) {
        if (n && typeof n.node_id === 'string' && !nodeSet.has(n.node_id)) {
            nodeSet.add(n.node_id);
            nodeOrder.push(n.node_id);
        }
    }

    const adj = new Map();
    const inDegree = new Map();
    const layer = new Map();
    for (const nid of nodeOrder) {
        adj.set(nid, []);
        inDegree.set(nid, 0);
        layer.set(nid, 0);
    }

    for (const e of edges || []) {
        if (!e || !nodeSet.has(e.from) || !nodeSet.has(e.to) || e.from === e.to) {
            continue;
        }
        adj.get(e.from).push(e.to);
        inDegree.set(e.to, inDegree.get(e.to) + 1);
    }

    // Kahn BFS preserving declaration order for deterministic tie-breaking.
    const queue = [];
    for (const nid of nodeOrder) {
        if (inDegree.get(nid) === 0) {
            queue.push(nid);
        }
    }

    const visitedOrder = [];
    const visitedSet = new Set();
    let head = 0;
    while (head < queue.length) {
        const u = queue[head++];
        visitedSet.add(u);
        visitedOrder.push(u);
        const uLayer = layer.get(u);
        for (const v of adj.get(u)) {
            const nextLayer = uLayer + 1;
            if (nextLayer > layer.get(v)) {
                layer.set(v, nextLayer);
            }
            const deg = inDegree.get(v) - 1;
            inDegree.set(v, deg);
            if (deg === 0) {
                queue.push(v);
            }
        }
    }

    // Fallback for any nodes involved in an unsaved draft cycle.
    if (visitedSet.size < nodeOrder.length) {
        let maxLayer = 0;
        for (const nid of visitedOrder) {
            if (layer.get(nid) > maxLayer) maxLayer = layer.get(nid);
        }
        const cycleLayer = visitedOrder.length > 0 ? maxLayer + 1 : 0;
        for (const nid of nodeOrder) {
            if (!visitedSet.has(nid)) {
                layer.set(nid, cycleLayer);
                visitedOrder.push(nid);
            }
        }
    }

    // Group nodes by layer in deterministic topological/declaration order.
    const layers = new Map();
    for (const nid of visitedOrder) {
        const l = layer.get(nid);
        if (!layers.has(l)) {
            layers.set(l, []);
        }
        layers.get(l).push(nid);
    }

    const sortedLayers = Array.from(layers.keys()).sort((a, b) => a - b);
    for (const l of sortedLayers) {
        const bucket = layers.get(l);
        for (let row = 0; row < bucket.length; row += 1) {
            positions.set(bucket[row], {
                x: l * LAYER_X_STEP + LAYER_X_OFFSET,
                y: row * ROW_Y_STEP + ROW_Y_OFFSET,
            });
        }
    }

    return positions;
}

function buildCubicBezierPath(x1, y1, x2, y2) {
    const dx = x2 - x1;
    let cpOffset;
    if (dx >= 0) {
        cpOffset = Math.max(48, Math.min(180, dx * 0.5));
    } else {
        cpOffset = Math.max(72, Math.min(200, Math.abs(dx) * 0.35 + 64));
    }
    const cx1 = x1 + cpOffset;
    const cy1 = y1;
    const cx2 = x2 - cpOffset;
    const cy2 = y2;
    const d = `M ${x1} ${y1} C ${cx1} ${cy1}, ${cx2} ${cy2}, ${x2} ${y2}`;
    // Midpoint at t = 0.5
    const mx = 0.125 * x1 + 0.375 * cx1 + 0.375 * cx2 + 0.125 * x2;
    const my = 0.125 * y1 + 0.375 * cy1 + 0.375 * cy2 + 0.125 * y2;
    return { d, mx, my };
}

function isEditableElement(el) {
    if (!el || typeof el !== 'object') return false;
    const tag = (el.tagName || '').toUpperCase();
    if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') {
        return true;
    }
    if (el.isContentEditable) {
        return true;
    }
    return false;
}

/**
 * Create a self-contained, zero-CDN interactive DAG canvas mounted inside `containerEl`.
 *
 * @param {HTMLElement} containerEl
 * @param {object} [callbacks]
 * @param {(nodeId: string|null) => void} [callbacks.onSelectNode]
 * @param {(edgeKey: string|null) => void} [callbacks.onSelectEdge]
 * @param {(dag: object) => void} [callbacks.onChange]
 * @param {(capability: object, coords: {x: number, y: number}) => void} [callbacks.onDropCapability]
 */
export function createWorkflowCanvas(containerEl, callbacks = {}) {
    if (!containerEl || !(containerEl instanceof HTMLElement)) {
        throw new TypeError('createWorkflowCanvas requires a valid HTMLElement container');
    }

    const cb = {
        onSelectNode: typeof callbacks.onSelectNode === 'function' ? callbacks.onSelectNode : null,
        onSelectEdge: typeof callbacks.onSelectEdge === 'function' ? callbacks.onSelectEdge : null,
        onChange: typeof callbacks.onChange === 'function' ? callbacks.onChange : null,
        onDropCapability: typeof callbacks.onDropCapability === 'function' ? callbacks.onDropCapability : null,
    };

    _canvasInstanceSeq += 1;
    const instanceId = _canvasInstanceSeq;
    const svgNs = resolveSvgNamespace();

    const arrowDefaultId = `wf-arrow-${instanceId}`;
    const arrowSelectedId = `wf-arrow-sel-${instanceId}`;
    const arrowDraftId = `wf-arrow-draft-${instanceId}`;

    // -----------------------------------------------------------------------
    // Internal State
    // -----------------------------------------------------------------------
    const state = {
        nodes: [],
        nodeMap: new Map(),
        edges: [],
        edgeMap: new Map(),
        viewport: { x: 0, y: 0, zoom: 1 },
        selectedNodeId: null,
        selectedEdgeKey: null,
        statusMap: new Map(),
        undoStack: [],
        redoStack: [],
        lastCoalesceKey: null,
        lastCoalesceTs: 0,
        destroyed: false,
    };

    // DOM Element caches for O(1) in-place updates
    const nodeEls = new Map(); // node_id -> HTMLElement
    const edgeEls = new Map(); // edgeKey -> { group, hitPath, visiblePath, labelGroup, labelRect, labelText }

    // Active pointer interaction state
    const interaction = {
        mode: null, // 'drag-node' | 'pan' | 'connect'
        pointerId: null,
        nodeId: null,
        startClientX: 0,
        startClientY: 0,
        startWorldX: 0,
        startWorldY: 0,
        startViewportX: 0,
        startViewportY: 0,
        hasMoved: false,
        pendingX: 0,
        pendingY: 0,
        draftFromNodeId: null,
        hoveredPortEl: null,
        rafId: 0,
    };

    // -----------------------------------------------------------------------
    // Mount DOM Structure
    // -----------------------------------------------------------------------
    containerEl.textContent = '';

    const rootEl = document.createElement('div');
    rootEl.className = 'wf-canvas-root';
    rootEl.setAttribute('role', 'application');
    rootEl.setAttribute('aria-label', 'Workflow DAG Canvas');
    rootEl.setAttribute('tabindex', '0');
    rootEl.dataset.zoom = '100';
    rootEl.style.position = 'relative';
    rootEl.style.width = '100%';
    rootEl.style.height = '100%';
    rootEl.style.minHeight = '520px';
    rootEl.style.overflow = 'hidden';
    rootEl.style.userSelect = 'none';
    rootEl.style.touchAction = 'none';

    const viewportEl = document.createElement('div');
    viewportEl.className = 'wf-canvas-transform';
    viewportEl.style.position = 'absolute';
    viewportEl.style.left = '0';
    viewportEl.style.top = '0';
    viewportEl.style.overflow = 'visible';
    viewportEl.style.background = 'none';
    viewportEl.style.minHeight = '0';
    viewportEl.style.transformOrigin = '0 0';
    viewportEl.style.willChange = 'transform';
    viewportEl.style.pointerEvents = 'none';

    // SVG Edges Layer
    const svgEl = createSvgEl(svgNs, 'svg', {
        class: 'wf-edges-layer',
        'aria-hidden': 'true',
    });
    svgEl.style.position = 'absolute';
    svgEl.style.left = '0';
    svgEl.style.top = '0';
    svgEl.style.width = '1px';
    svgEl.style.height = '1px';
    svgEl.style.overflow = 'visible';
    svgEl.style.pointerEvents = 'none';

    const defsEl = createSvgEl(svgNs, 'defs');
    const buildArrowMarker = (id, className) => {
        const marker = createSvgEl(svgNs, 'marker', {
            id,
            class: className,
            viewBox: '0 0 10 10',
            refX: '8.5',
            refY: '5',
            markerWidth: '7',
            markerHeight: '7',
            orient: 'auto-start-reverse',
        });
        const path = createSvgEl(svgNs, 'path', {
            d: 'M 0 1.2 L 9 5 L 0 8.8 z',
            fill: 'currentColor',
        });
        marker.appendChild(path);
        return marker;
    };
    defsEl.appendChild(buildArrowMarker(arrowDefaultId, 'wf-edge-marker wf-edge-marker-default'));
    defsEl.appendChild(buildArrowMarker(arrowSelectedId, 'wf-edge-marker wf-edge-marker-selected'));
    defsEl.appendChild(buildArrowMarker(arrowDraftId, 'wf-edge-marker wf-edge-marker-draft'));
    svgEl.appendChild(defsEl);

    const edgesGroupEl = createSvgEl(svgNs, 'g', { class: 'wf-edges-group' });
    svgEl.appendChild(edgesGroupEl);

    const draftEdgeEl = createSvgEl(svgNs, 'path', {
        class: 'wf-edge-draft',
        fill: 'none',
        'marker-end': `url(#${arrowDraftId})`,
    });
    draftEdgeEl.style.display = 'none';
    draftEdgeEl.style.pointerEvents = 'none';
    svgEl.appendChild(draftEdgeEl);

    // DOM Nodes Layer
    const nodesLayerEl = document.createElement('div');
    nodesLayerEl.className = 'wf-nodes-layer';
    nodesLayerEl.style.position = 'absolute';
    nodesLayerEl.style.left = '0';
    nodesLayerEl.style.top = '0';
    nodesLayerEl.style.overflow = 'visible';
    nodesLayerEl.style.pointerEvents = 'auto';

    // Empty State Hint
    const emptyHintEl = document.createElement('div');
    emptyHintEl.className = 'wf-canvas-empty';
    emptyHintEl.textContent = 'Drag a capability from the left palette or add a node to start building.';
    emptyHintEl.style.pointerEvents = 'none';

    // Subtle Zoom Readout
    const zoomIndicatorEl = document.createElement('div');
    zoomIndicatorEl.className = 'wf-canvas-zoom-indicator';
    zoomIndicatorEl.setAttribute('aria-live', 'polite');
    zoomIndicatorEl.style.pointerEvents = 'none';
    zoomIndicatorEl.textContent = '100%';

    viewportEl.appendChild(svgEl);
    viewportEl.appendChild(nodesLayerEl);
    rootEl.appendChild(viewportEl);
    rootEl.appendChild(emptyHintEl);
    rootEl.appendChild(zoomIndicatorEl);
    containerEl.appendChild(rootEl);

    // -----------------------------------------------------------------------
    // Coordinate & Transform Helpers
    // -----------------------------------------------------------------------
    function applyViewportTransform() {
        const { x, y, zoom } = state.viewport;
        viewportEl.style.transform = `translate3d(${x}px, ${y}px, 0) scale(${zoom})`;
        const pct = Math.round(zoom * 100);
        rootEl.dataset.zoom = String(pct);
        zoomIndicatorEl.textContent = `${pct}%`;
    }

    function clientToWorld(clientX, clientY) {
        const rect = rootEl.getBoundingClientRect();
        const sx = clientX - rect.left;
        const sy = clientY - rect.top;
        return {
            x: (sx - state.viewport.x) / state.viewport.zoom,
            y: (sy - state.viewport.y) / state.viewport.zoom,
        };
    }

    function getNodeSize(nodeId) {
        const el = nodeEls.get(nodeId);
        if (el) {
            const w = el.offsetWidth;
            const h = el.offsetHeight;
            if (w > 0 && h > 0) {
                return { width: w, height: h };
            }
        }
        return { width: DEFAULT_NODE_WIDTH, height: DEFAULT_NODE_HEIGHT };
    }

    function getPortAnchor(nodeId, portSide) {
        const node = state.nodeMap.get(nodeId);
        if (!node) return { x: 0, y: 0 };
        const { width, height } = getNodeSize(nodeId);
        if (portSide === 'out') {
            return {
                x: node.position.x + width,
                y: node.position.y + height / 2,
            };
        }
        return {
            x: node.position.x,
            y: node.position.y + height / 2,
        };
    }

    function updateEmptyHint() {
        emptyHintEl.style.display = state.nodes.length === 0 ? '' : 'none';
    }

    // -----------------------------------------------------------------------
    // Serialization & Undo/Redo Snapshots
    // -----------------------------------------------------------------------
    function serializeNode(node) {
        const out = {
            node_id: node.node_id,
            node_type: node.node_type,
            label: node.label,
            capability_id: node.capability_id || null,
            config: deepClone(isPlainObject(node.config) ? node.config : {}),
            position: {
                x: Math.round(Number(node.position?.x) || 0),
                y: Math.round(Number(node.position?.y) || 0),
            },
        };
        if (isPlainObject(node.input)) {
            out.input = deepClone(node.input);
        }
        if (typeof node.risk_level === 'string' && node.risk_level) {
            out.risk_level = node.risk_level;
        }
        if (typeof node.requires_approval === 'boolean') {
            out.requires_approval = node.requires_approval;
        }
        if (Number.isInteger(node.timeout_sec)) {
            out.timeout_sec = node.timeout_sec;
        }
        if (isPlainObject(node.retry_policy)) {
            out.retry_policy = deepClone(node.retry_policy);
        }
        if (Number.isInteger(node.max_iterations)) {
            out.max_iterations = node.max_iterations;
        }
        if (typeof node.join_policy === 'string' && node.join_policy) {
            out.join_policy = node.join_policy;
        }
        return out;
    }

    function serializeEdge(edge) {
        const rawBranch = edge.condition_branch ?? edge.condition ?? edge.branch ?? null;
        const branch = (rawBranch !== null && rawBranch !== undefined && String(rawBranch).trim() !== '')
            ? String(rawBranch).trim()
            : null;
        const out = {
            from: edge.from,
            to: edge.to,
            condition_branch: branch,
        };
        if (branch !== null) {
            out.condition = branch;
        }
        return out;
    }

    function getDag() {
        return {
            nodes: state.nodes.map(serializeNode),
            edges: state.edges.map(serializeEdge),
            viewport: {
                x: Math.round(state.viewport.x * 100) / 100,
                y: Math.round(state.viewport.y * 100) / 100,
                zoom: Math.round(state.viewport.zoom * 1000) / 1000,
            },
        };
    }

    function captureSnapshot() {
        return {
            nodes: state.nodes.map(serializeNode),
            edges: state.edges.map(serializeEdge),
        };
    }

    function pushUndoSnapshot(coalesceKey = null) {
        const now = Date.now();
        if (
            coalesceKey &&
            state.lastCoalesceKey === coalesceKey &&
            now - state.lastCoalesceTs < UNDO_COALESCE_MS &&
            state.undoStack.length > 0
        ) {
            state.lastCoalesceTs = now;
            return;
        }
        state.lastCoalesceKey = coalesceKey;
        state.lastCoalesceTs = now;

        state.undoStack.push(captureSnapshot());
        while (state.undoStack.length > MAX_UNDO_STEPS) {
            state.undoStack.shift();
        }
        state.redoStack.length = 0;
    }

    function emitChange() {
        if (cb.onChange) {
            cb.onChange(getDag());
        }
    }

    // -----------------------------------------------------------------------
    // Node Normalization
    // -----------------------------------------------------------------------
    function normalizeNodeSpec(raw, existingIds, fallbackPos) {
        const spec = isPlainObject(raw) ? raw : {};
        const preferredId = spec.node_id ?? spec.id ?? spec.capability_id ?? spec.node_type ?? 'step';
        const nodeId = generateUniqueNodeId(preferredId, existingIds);
        const nodeType = inferNodeType(spec);
        const rawCap = typeof spec.capability_id === 'string' ? spec.capability_id.trim() : '';
        const capabilityId = rawCap || null;
        const rawLabel = spec.label ?? spec.title ?? spec.display_name ?? capabilityId ?? nodeId;
        const label = String(rawLabel).trim() || nodeId;

        const node = {
            node_id: nodeId,
            node_type: nodeType,
            label,
            capability_id: capabilityId,
            config: isPlainObject(spec.config) ? deepClone(spec.config) : {},
            position: hasValidPosition(spec.position)
                ? { x: Math.round(Number(spec.position.x)), y: Math.round(Number(spec.position.y)) }
                : (fallbackPos
                    ? { x: Math.round(fallbackPos.x), y: Math.round(fallbackPos.y) }
                    : { x: LAYER_X_OFFSET, y: ROW_Y_OFFSET }),
        };

        if (isPlainObject(spec.input)) {
            node.input = deepClone(spec.input);
        }
        if (typeof spec.risk_level === 'string' && spec.risk_level.trim()) {
            node.risk_level = spec.risk_level.trim().toLowerCase();
        }
        if (typeof spec.requires_approval === 'boolean') {
            node.requires_approval = spec.requires_approval;
        }
        if (Number.isInteger(spec.timeout_sec)) {
            node.timeout_sec = spec.timeout_sec;
        }
        if (isPlainObject(spec.retry_policy)) {
            node.retry_policy = deepClone(spec.retry_policy);
        }
        if (Number.isInteger(spec.max_iterations)) {
            node.max_iterations = spec.max_iterations;
        }
        if (typeof spec.join_policy === 'string' && spec.join_policy.trim()) {
            node.join_policy = spec.join_policy.trim();
        }
        return node;
    }

    // -----------------------------------------------------------------------
    // DOM Node Rendering & In-Place Updates
    // -----------------------------------------------------------------------
    function applyStatusClassToNodeEl(el, status) {
        for (const st of VALID_STEP_STATUSES) {
            el.classList.remove(`is-status-${st}`);
        }
        const dotEl = el.querySelector('.wf-node-status-dot');
        if (status && VALID_STEP_STATUS_SET.has(status)) {
            el.classList.add(`is-status-${status}`);
            el.dataset.status = status;
            if (dotEl) {
                const statusLabel = STATUS_LABELS[status] || status;
                dotEl.title = statusLabel;
                dotEl.setAttribute('aria-label', statusLabel);
            }
        } else {
            delete el.dataset.status;
            if (dotEl) {
                dotEl.title = '';
                dotEl.removeAttribute('aria-label');
            }
        }
    }

    function updateNodeElementContent(el, node) {
        const meta = NODE_TYPE_META[node.node_type] || { badge: node.node_type, icon: '•' };

        // Sync type class cleanly while preserving selection & status classes
        for (const t of VALID_NODE_TYPES) {
            el.classList.remove(`wf-node-type-${t}`);
        }
        el.classList.add(`wf-node-type-${node.node_type}`);
        el.dataset.nodeId = node.node_id;
        el.dataset.nodeType = node.node_type;

        el.style.left = `${node.position.x}px`;
        el.style.top = `${node.position.y}px`;

        const badgeIconEl = el.querySelector('.wf-node-type-icon');
        if (badgeIconEl) badgeIconEl.textContent = meta.icon;

        const badgeTextEl = el.querySelector('.wf-node-type-text');
        if (badgeTextEl) badgeTextEl.textContent = meta.badge;

        const riskEl = el.querySelector('.wf-node-risk');
        if (riskEl) {
            riskEl.classList.remove('wf-risk-low', 'wf-risk-medium', 'wf-risk-high');
            const risk = node.risk_level;
            if (risk === 'high' || risk === 'medium' || risk === 'low') {
                riskEl.classList.add(`wf-risk-${risk}`);
                riskEl.textContent = risk.toUpperCase();
                riskEl.style.display = '';
            } else {
                riskEl.textContent = '';
                riskEl.style.display = 'none';
            }
        }

        const labelEl = el.querySelector('.wf-node-label');
        if (labelEl) {
            labelEl.textContent = node.label;
            labelEl.title = node.label;
        }

        const subEl = el.querySelector('.wf-node-sub');
        if (subEl) {
            const subText = node.capability_id || node.node_id;
            subEl.textContent = subText;
            subEl.title = subText;
        }

        // Port visibility based on node type (trigger has no default input; sink has no default output)
        const hasIncoming = state.edges.some((e) => e.to === node.node_id);
        const hasOutgoing = state.edges.some((e) => e.from === node.node_id);

        const inPort = el.querySelector('.wf-port-in');
        if (inPort) {
            inPort.style.display = (node.node_type === 'trigger' && !hasIncoming) ? 'none' : '';
            inPort.dataset.nodeId = node.node_id;
        }
        const outPort = el.querySelector('.wf-port-out');
        if (outPort) {
            outPort.style.display = (node.node_type === 'sink' && !hasOutgoing) ? 'none' : '';
            outPort.dataset.nodeId = node.node_id;
        }
    }

    function createNodeElement(node) {
        const el = document.createElement('div');
        el.className = `wf-node wf-node-type-${node.node_type}`;
        el.dataset.nodeId = node.node_id;
        el.dataset.nodeType = node.node_type;
        el.setAttribute('role', 'group');
        el.setAttribute('aria-label', node.label);
        el.style.position = 'absolute';

        // Input Port
        const inPort = document.createElement('button');
        inPort.type = 'button';
        inPort.className = 'wf-port wf-port-in';
        inPort.dataset.port = 'in';
        inPort.dataset.nodeId = node.node_id;
        inPort.setAttribute('aria-label', `Input port for ${node.label}`);
        inPort.title = 'Input port';

        // Header
        const headerEl = document.createElement('div');
        headerEl.className = 'wf-node-header';

        const badgeEl = document.createElement('span');
        badgeEl.className = 'wf-node-badge';
        const iconSpan = document.createElement('span');
        iconSpan.className = 'wf-node-type-icon';
        iconSpan.setAttribute('aria-hidden', 'true');
        const textSpan = document.createElement('span');
        textSpan.className = 'wf-node-type-text';
        badgeEl.appendChild(iconSpan);
        badgeEl.appendChild(textSpan);

        const headerRight = document.createElement('span');
        headerRight.className = 'wf-node-header-meta';

        const riskEl = document.createElement('span');
        riskEl.className = 'wf-node-risk';
        riskEl.style.display = 'none';

        const statusDotEl = document.createElement('span');
        statusDotEl.className = 'wf-node-status-dot';

        headerRight.appendChild(riskEl);
        headerRight.appendChild(statusDotEl);
        headerEl.appendChild(badgeEl);
        headerEl.appendChild(headerRight);

        // Body
        const bodyEl = document.createElement('div');
        bodyEl.className = 'wf-node-body';

        const labelEl = document.createElement('div');
        labelEl.className = 'wf-node-label';

        const subEl = document.createElement('div');
        subEl.className = 'wf-node-sub';

        bodyEl.appendChild(labelEl);
        bodyEl.appendChild(subEl);

        // Output Port
        const outPort = document.createElement('button');
        outPort.type = 'button';
        outPort.className = 'wf-port wf-port-out';
        outPort.dataset.port = 'out';
        outPort.dataset.nodeId = node.node_id;
        outPort.setAttribute('aria-label', `Output port for ${node.label}`);
        outPort.title = 'Drag to connect';

        el.appendChild(inPort);
        el.appendChild(headerEl);
        el.appendChild(bodyEl);
        el.appendChild(outPort);

        updateNodeElementContent(el, node);

        if (state.selectedNodeId === node.node_id) {
            el.classList.add('is-selected');
        }
        const liveStatus = state.statusMap.get(node.node_id);
        if (liveStatus) {
            applyStatusClassToNodeEl(el, liveStatus);
        }

        return el;
    }

    // -----------------------------------------------------------------------
    // SVG Edge Rendering & Live Geometry Updates
    // -----------------------------------------------------------------------
    function updateEdgeGeometry(edgeKey) {
        const edge = state.edgeMap.get(edgeKey);
        const rec = edgeEls.get(edgeKey);
        if (!edge || !rec) return;

        const p1 = getPortAnchor(edge.from, 'out');
        const p2 = getPortAnchor(edge.to, 'in');
        const { d, mx, my } = buildCubicBezierPath(p1.x, p1.y, p2.x, p2.y);

        rec.hitPath.setAttribute('d', d);
        rec.visiblePath.setAttribute('d', d);

        if (edge.condition_branch) {
            const labelStr = edge.condition_branch;
            rec.labelText.textContent = labelStr;
            const pillW = Math.max(36, Math.min(180, labelStr.length * 7 + 16));
            const pillH = 20;
            rec.labelRect.setAttribute('x', String(mx - pillW / 2));
            rec.labelRect.setAttribute('y', String(my - pillH / 2));
            rec.labelRect.setAttribute('width', String(pillW));
            rec.labelRect.setAttribute('height', String(pillH));
            rec.labelText.setAttribute('x', String(mx));
            rec.labelText.setAttribute('y', String(my + 4));
            rec.labelGroup.style.display = '';
        } else {
            rec.labelGroup.style.display = 'none';
        }
    }

    function createEdgeElement(edge) {
        const edgeKey = makeEdgeKey(edge.from, edge.to);
        const isSelected = state.selectedEdgeKey === edgeKey;

        const group = createSvgEl(svgNs, 'g', {
            class: isSelected ? 'wf-edge-group is-selected' : 'wf-edge-group',
            'data-edge-key': edgeKey,
            'data-from': edge.from,
            'data-to': edge.to,
        });
        group.style.pointerEvents = 'auto';

        const hitPath = createSvgEl(svgNs, 'path', {
            class: 'wf-edge-hit',
            fill: 'none',
            stroke: 'transparent',
            'stroke-width': '16',
        });
        hitPath.style.pointerEvents = 'stroke';
        hitPath.style.cursor = 'pointer';

        const visiblePath = createSvgEl(svgNs, 'path', {
            class: 'wf-edge-path',
            fill: 'none',
            'marker-end': `url(#${isSelected ? arrowSelectedId : arrowDefaultId})`,
        });
        visiblePath.style.pointerEvents = 'auto';

        const labelGroup = createSvgEl(svgNs, 'g', {
            class: 'wf-edge-label-group',
        });
        labelGroup.style.cursor = 'pointer';
        labelGroup.style.display = 'none';

        const labelRect = createSvgEl(svgNs, 'rect', {
            class: 'wf-edge-label-bg',
            rx: '10',
            ry: '10',
        });

        const labelText = createSvgEl(svgNs, 'text', {
            class: 'wf-edge-label',
            'text-anchor': 'middle',
        });

        labelGroup.appendChild(labelRect);
        labelGroup.appendChild(labelText);

        group.appendChild(hitPath);
        group.appendChild(visiblePath);
        group.appendChild(labelGroup);

        const rec = { group, hitPath, visiblePath, labelGroup, labelRect, labelText };
        edgeEls.set(edgeKey, rec);
        edgesGroupEl.appendChild(group);
        updateEdgeGeometry(edgeKey);
        return rec;
    }

    function updateIncidentEdges(nodeId) {
        for (const edge of state.edges) {
            if (edge.from === nodeId || edge.to === nodeId) {
                updateEdgeGeometry(makeEdgeKey(edge.from, edge.to));
            }
        }
    }

    function updateAllEdges() {
        for (const edge of state.edges) {
            updateEdgeGeometry(makeEdgeKey(edge.from, edge.to));
        }
    }

    function renderAll() {
        nodesLayerEl.textContent = '';
        edgesGroupEl.textContent = '';
        nodeEls.clear();
        edgeEls.clear();

        const frag = document.createDocumentFragment();
        for (const node of state.nodes) {
            const el = createNodeElement(node);
            nodeEls.set(node.node_id, el);
            frag.appendChild(el);
        }
        nodesLayerEl.appendChild(frag);

        for (const edge of state.edges) {
            createEdgeElement(edge);
        }

        updateEmptyHint();
        applyViewportTransform();

        // Re-sync edge anchors after layout settles (covers custom CSS node heights)
        if (typeof requestAnimationFrame === 'function') {
            requestAnimationFrame(() => {
                if (!state.destroyed) {
                    updateAllEdges();
                }
            });
        }
    }

    // -----------------------------------------------------------------------
    // Selection Management
    // -----------------------------------------------------------------------
    function setSelection(nextNodeId, nextEdgeKey, notify = true) {
        const prevNodeId = state.selectedNodeId;
        const prevEdgeKey = state.selectedEdgeKey;

        if (prevNodeId && prevNodeId !== nextNodeId) {
            const prevEl = nodeEls.get(prevNodeId);
            if (prevEl) prevEl.classList.remove('is-selected');
        }
        if (prevEdgeKey && prevEdgeKey !== nextEdgeKey) {
            const prevRec = edgeEls.get(prevEdgeKey);
            if (prevRec) {
                prevRec.group.classList.remove('is-selected');
                prevRec.visiblePath.setAttribute('marker-end', `url(#${arrowDefaultId})`);
            }
        }

        state.selectedNodeId = nextNodeId || null;
        state.selectedEdgeKey = nextEdgeKey || null;

        if (state.selectedNodeId) {
            const el = nodeEls.get(state.selectedNodeId);
            if (el) el.classList.add('is-selected');
        }
        if (state.selectedEdgeKey) {
            const rec = edgeEls.get(state.selectedEdgeKey);
            if (rec) {
                rec.group.classList.add('is-selected');
                rec.visiblePath.setAttribute('marker-end', `url(#${arrowSelectedId})`);
            }
        }

        if (!notify) return;

        if (prevEdgeKey !== state.selectedEdgeKey && cb.onSelectEdge) {
            cb.onSelectEdge(state.selectedEdgeKey);
        }
        if (prevNodeId !== state.selectedNodeId && cb.onSelectNode) {
            cb.onSelectNode(state.selectedNodeId);
        }
    }

    function selectNode(nodeId) {
        if (nodeId && !state.nodeMap.has(nodeId)) return;
        setSelection(nodeId || null, null, true);
    }

    function selectEdge(edgeKey) {
        if (edgeKey && !state.edgeMap.has(edgeKey)) return;
        setSelection(null, edgeKey || null, true);
    }

    // -----------------------------------------------------------------------
    // Edge Creation / Validation
    // -----------------------------------------------------------------------
    function canConnect(fromNodeId, toNodeId) {
        if (!fromNodeId || !toNodeId) return false;
        if (fromNodeId === toNodeId) return false; // reject self-loop
        if (!state.nodeMap.has(fromNodeId) || !state.nodeMap.has(toNodeId)) return false;
        const edgeKey = makeEdgeKey(fromNodeId, toNodeId);
        if (state.edgeMap.has(edgeKey)) return false; // reject duplicate edge
        if (state.edges.length >= MAX_DAG_EDGES) return false;
        let outCount = 0;
        for (const e of state.edges) {
            if (e.from === fromNodeId) outCount += 1;
        }
        if (outCount >= MAX_FANOUT_PER_NODE) return false;
        return true;
    }

    function addEdgeInternal(fromNodeId, toNodeId, conditionBranch = null) {
        if (!canConnect(fromNodeId, toNodeId)) {
            return null;
        }
        pushUndoSnapshot();
        const edge = {
            from: fromNodeId,
            to: toNodeId,
            condition_branch: conditionBranch ? String(conditionBranch).trim() || null : null,
        };
        const edgeKey = makeEdgeKey(edge.from, edge.to);
        state.edges.push(edge);
        state.edgeMap.set(edgeKey, edge);
        createEdgeElement(edge);
        setSelection(null, edgeKey, true);
        emitChange();
        return serializeEdge(edge);
    }

    // -----------------------------------------------------------------------
    // Pointer Interaction Handlers (Node Drag, Port Connect, Background Pan)
    // -----------------------------------------------------------------------
    function clearHoveredPort() {
        if (interaction.hoveredPortEl) {
            interaction.hoveredPortEl.classList.remove('is-port-target');
            interaction.hoveredPortEl = null;
        }
    }

    function flushInteractionFrame() {
        interaction.rafId = 0;
        if (state.destroyed || !interaction.mode) return;

        if (interaction.mode === 'drag-node') {
            const node = state.nodeMap.get(interaction.nodeId);
            const el = nodeEls.get(interaction.nodeId);
            if (node && el) {
                node.position.x = interaction.pendingX;
                node.position.y = interaction.pendingY;
                el.style.left = `${node.position.x}px`;
                el.style.top = `${node.position.y}px`;
                updateIncidentEdges(node.node_id);
            }
        } else if (interaction.mode === 'pan') {
            state.viewport.x = interaction.pendingX;
            state.viewport.y = interaction.pendingY;
            applyViewportTransform();
        } else if (interaction.mode === 'connect') {
            const p1 = getPortAnchor(interaction.draftFromNodeId, 'out');
            const { d } = buildCubicBezierPath(p1.x, p1.y, interaction.pendingX, interaction.pendingY);
            draftEdgeEl.setAttribute('d', d);
        }
    }

    function scheduleInteractionFrame() {
        if (interaction.rafId) return;
        if (typeof requestAnimationFrame === 'function') {
            interaction.rafId = requestAnimationFrame(flushInteractionFrame);
        } else {
            flushInteractionFrame();
        }
    }

    function resolveTargetPortFromPoint(clientX, clientY) {
        if (typeof document.elementFromPoint !== 'function') return null;
        const hit = document.elementFromPoint(clientX, clientY);
        if (!hit || !rootEl.contains(hit)) return null;

        const directPort = hit.closest('.wf-port-in');
        if (directPort && directPort.dataset.nodeId) {
            return { portEl: directPort, nodeId: directPort.dataset.nodeId };
        }
        const nodeEl = hit.closest('.wf-node');
        if (nodeEl && nodeEl.dataset.nodeId) {
            const inPort = nodeEl.querySelector('.wf-port-in');
            if (inPort && inPort.style.display !== 'none') {
                return { portEl: inPort, nodeId: nodeEl.dataset.nodeId };
            }
        }
        return null;
    }

    function handlePointerDown(e) {
        if (state.destroyed) return;
        if (e.button !== 0 && e.button !== 1) return;

        // Focus canvas so Delete/Undo shortcuts work without stealing focus from modals
        if (typeof rootEl.focus === 'function') {
            try {
                rootEl.focus({ preventScroll: true });
            } catch (_) {
                rootEl.focus();
            }
        }

        const target = e.target;

        // 1. Output port drag -> start edge connection
        const outPortEl = target.closest ? target.closest('.wf-port-out') : null;
        if (outPortEl && e.button === 0 && outPortEl.dataset.nodeId) {
            const fromNodeId = outPortEl.dataset.nodeId;
            if (!state.nodeMap.has(fromNodeId)) return;

            e.preventDefault();
            e.stopPropagation();

            interaction.mode = 'connect';
            interaction.pointerId = e.pointerId;
            interaction.draftFromNodeId = fromNodeId;
            interaction.startClientX = e.clientX;
            interaction.startClientY = e.clientY;
            const worldPos = clientToWorld(e.clientX, e.clientY);
            interaction.pendingX = worldPos.x;
            interaction.pendingY = worldPos.y;

            const p1 = getPortAnchor(fromNodeId, 'out');
            const { d } = buildCubicBezierPath(p1.x, p1.y, worldPos.x, worldPos.y);
            draftEdgeEl.setAttribute('d', d);
            draftEdgeEl.style.display = '';
            rootEl.classList.add('is-connecting');

            if (typeof rootEl.setPointerCapture === 'function') {
                try { rootEl.setPointerCapture(e.pointerId); } catch (_) { /* ignore */ }
            }
            return;
        }

        // Ignore starting node drag from input port button
        const inPortEl = target.closest ? target.closest('.wf-port-in') : null;
        if (inPortEl) {
            e.preventDefault();
            e.stopPropagation();
            return;
        }

        // 2. Node card click / drag
        const nodeEl = target.closest ? target.closest('.wf-node') : null;
        if (nodeEl && e.button === 0 && nodeEl.dataset.nodeId) {
            const nodeId = nodeEl.dataset.nodeId;
            const node = state.nodeMap.get(nodeId);
            if (!node) return;

            e.preventDefault();
            e.stopPropagation();

            setSelection(nodeId, null, true);

            interaction.mode = 'drag-node';
            interaction.pointerId = e.pointerId;
            interaction.nodeId = nodeId;
            interaction.startClientX = e.clientX;
            interaction.startClientY = e.clientY;
            interaction.startWorldX = node.position.x;
            interaction.startWorldY = node.position.y;
            interaction.pendingX = node.position.x;
            interaction.pendingY = node.position.y;
            interaction.hasMoved = false;

            if (typeof rootEl.setPointerCapture === 'function') {
                try { rootEl.setPointerCapture(e.pointerId); } catch (_) { /* ignore */ }
            }
            return;
        }

        // 3. Edge click -> select edge
        const edgeGroupEl = target.closest ? target.closest('.wf-edge-group') : null;
        if (edgeGroupEl && e.button === 0 && edgeGroupEl.dataset.edgeKey) {
            const edgeKey = edgeGroupEl.dataset.edgeKey;
            if (state.edgeMap.has(edgeKey)) {
                e.preventDefault();
                e.stopPropagation();
                setSelection(null, edgeKey, true);
                return;
            }
        }

        // 4. Empty canvas background -> pan
        e.preventDefault();
        interaction.mode = 'pan';
        interaction.pointerId = e.pointerId;
        interaction.startClientX = e.clientX;
        interaction.startClientY = e.clientY;
        interaction.startViewportX = state.viewport.x;
        interaction.startViewportY = state.viewport.y;
        interaction.pendingX = state.viewport.x;
        interaction.pendingY = state.viewport.y;
        interaction.hasMoved = false;

        rootEl.classList.add('is-panning');
        if (typeof rootEl.setPointerCapture === 'function') {
            try { rootEl.setPointerCapture(e.pointerId); } catch (_) { /* ignore */ }
        }
    }

    function handlePointerMove(e) {
        if (state.destroyed || !interaction.mode) return;
        if (interaction.pointerId !== null && e.pointerId !== interaction.pointerId) return;

        if (interaction.mode === 'drag-node') {
            const screenDx = e.clientX - interaction.startClientX;
            const screenDy = e.clientY - interaction.startClientY;
            if (!interaction.hasMoved) {
                if (Math.hypot(screenDx, screenDy) < 3) return;
                interaction.hasMoved = true;
                pushUndoSnapshot();
                const el = nodeEls.get(interaction.nodeId);
                if (el) el.classList.add('is-dragging');
            }
            interaction.pendingX = interaction.startWorldX + screenDx / state.viewport.zoom;
            interaction.pendingY = interaction.startWorldY + screenDy / state.viewport.zoom;
            scheduleInteractionFrame();
        } else if (interaction.mode === 'pan') {
            const screenDx = e.clientX - interaction.startClientX;
            const screenDy = e.clientY - interaction.startClientY;
            if (!interaction.hasMoved && Math.hypot(screenDx, screenDy) >= 3) {
                interaction.hasMoved = true;
            }
            interaction.pendingX = interaction.startViewportX + screenDx;
            interaction.pendingY = interaction.startViewportY + screenDy;
            scheduleInteractionFrame();
        } else if (interaction.mode === 'connect') {
            const worldPos = clientToWorld(e.clientX, e.clientY);
            interaction.pendingX = worldPos.x;
            interaction.pendingY = worldPos.y;

            const candidate = resolveTargetPortFromPoint(e.clientX, e.clientY);
            if (candidate && canConnect(interaction.draftFromNodeId, candidate.nodeId)) {
                if (interaction.hoveredPortEl !== candidate.portEl) {
                    clearHoveredPort();
                    interaction.hoveredPortEl = candidate.portEl;
                    candidate.portEl.classList.add('is-port-target');
                }
                // Snap draft endpoint to valid port anchor for tactile feedback
                const anchor = getPortAnchor(candidate.nodeId, 'in');
                interaction.pendingX = anchor.x;
                interaction.pendingY = anchor.y;
            } else {
                clearHoveredPort();
            }

            scheduleInteractionFrame();
        }
    }

    function finishInteraction(e, cancelled = false) {
        if (!interaction.mode) return;
        if (e && interaction.pointerId !== null && e.pointerId !== interaction.pointerId) return;

        if (interaction.rafId) {
            cancelAnimationFrame(interaction.rafId);
            flushInteractionFrame();
        }

        if (typeof rootEl.releasePointerCapture === 'function' && interaction.pointerId !== null) {
            try { rootEl.releasePointerCapture(interaction.pointerId); } catch (_) { /* ignore */ }
        }

        const mode = interaction.mode;
        const nodeId = interaction.nodeId;
        const hasMoved = interaction.hasMoved;
        const draftFromNodeId = interaction.draftFromNodeId;

        interaction.mode = null;
        interaction.pointerId = null;
        interaction.nodeId = null;
        interaction.hasMoved = false;
        interaction.draftFromNodeId = null;

        if (mode === 'drag-node') {
            const el = nodeEls.get(nodeId);
            if (el) el.classList.remove('is-dragging');
            if (hasMoved) {
                const node = state.nodeMap.get(nodeId);
                if (node) {
                    node.position.x = Math.round(node.position.x);
                    node.position.y = Math.round(node.position.y);
                    if (el) {
                        el.style.left = `${node.position.x}px`;
                        el.style.top = `${node.position.y}px`;
                    }
                    updateIncidentEdges(nodeId);
                }
                emitChange();
            }
        } else if (mode === 'pan') {
            rootEl.classList.remove('is-panning');
            if (!hasMoved && !cancelled && e && e.button === 0) {
                setSelection(null, null, true);
            }
        } else if (mode === 'connect') {
            draftEdgeEl.style.display = 'none';
            rootEl.classList.remove('is-connecting');
            clearHoveredPort();

            if (!cancelled && e) {
                const candidate = resolveTargetPortFromPoint(e.clientX, e.clientY);
                if (candidate && canConnect(draftFromNodeId, candidate.nodeId)) {
                    addEdgeInternal(draftFromNodeId, candidate.nodeId, null);
                }
            }
        }
    }

    function handlePointerUp(e) {
        finishInteraction(e, false);
    }

    function handlePointerCancel(e) {
        finishInteraction(e, true);
    }

    // -----------------------------------------------------------------------
    // Wheel Zoom & Drag-and-Drop from Capability Palette
    // -----------------------------------------------------------------------
    function zoomAtPoint(nextZoom, screenX, screenY) {
        const clamped = clamp(nextZoom, MIN_ZOOM, MAX_ZOOM);
        const prevZoom = state.viewport.zoom;
        if (Math.abs(clamped - prevZoom) < 0.0001) return;

        const worldX = (screenX - state.viewport.x) / prevZoom;
        const worldY = (screenY - state.viewport.y) / prevZoom;

        state.viewport.zoom = clamped;
        state.viewport.x = screenX - worldX * clamped;
        state.viewport.y = screenY - worldY * clamped;
        applyViewportTransform();
    }

    function handleWheel(e) {
        if (state.destroyed) return;
        e.preventDefault();

        const rect = rootEl.getBoundingClientRect();
        const sx = e.clientX - rect.left;
        const sy = e.clientY - rect.top;
        const direction = e.deltaY < 0 ? 1 : -1;
        const factor = direction > 0 ? WHEEL_ZOOM_STEP : (1 / WHEEL_ZOOM_STEP);
        zoomAtPoint(state.viewport.zoom * factor, sx, sy);
    }

    function hasCapabilityPayload(dataTransfer) {
        if (!dataTransfer || !dataTransfer.types) return false;
        const types = Array.from(dataTransfer.types);
        return types.includes('application/x-pb-capability');
    }

    function handleDragOver(e) {
        if (state.destroyed) return;
        if (!hasCapabilityPayload(e.dataTransfer)) return;
        e.preventDefault();
        if (e.dataTransfer) {
            e.dataTransfer.dropEffect = 'copy';
        }
        rootEl.classList.add('is-drag-over');
    }

    function handleDragLeave(e) {
        if (state.destroyed) return;
        if (!e.relatedTarget || !rootEl.contains(e.relatedTarget)) {
            rootEl.classList.remove('is-drag-over');
        }
    }

    function handleDrop(e) {
        if (state.destroyed) return;
        rootEl.classList.remove('is-drag-over');
        if (!e.dataTransfer) return;

        const raw = e.dataTransfer.getData('application/x-pb-capability');
        if (!raw) return;

        e.preventDefault();
        e.stopPropagation();

        let cap = null;
        try {
            cap = JSON.parse(raw);
        } catch (_) {
            return;
        }
        if (!cap || typeof cap !== 'object') return;

        const worldPos = clientToWorld(e.clientX, e.clientY);
        const coords = {
            x: Math.round(worldPos.x),
            y: Math.round(worldPos.y),
        };

        if (cb.onDropCapability) {
            cb.onDropCapability(cap, coords);
        }
    }

    // -----------------------------------------------------------------------
    // Keyboard Shortcuts (Delete / Backspace / Undo / Redo / Escape)
    // -----------------------------------------------------------------------
    function handleKeyDown(e) {
        if (state.destroyed || !rootEl.isConnected) return;
        if (isEditableElement(document.activeElement)) return;

        // Only handle shortcuts when canvas has focus or owns an active selection
        const canvasFocused = document.activeElement === rootEl || rootEl.contains(document.activeElement);
        const hasSelection = Boolean(state.selectedNodeId || state.selectedEdgeKey);
        if (!canvasFocused && !hasSelection) return;

        if (e.key === 'Delete' || e.key === 'Backspace') {
            if (hasSelection) {
                e.preventDefault();
                deleteSelection();
            }
            return;
        }

        if (e.key === 'Escape') {
            if (interaction.mode === 'connect') {
                e.preventDefault();
                finishInteraction(null, true);
            } else if (hasSelection) {
                e.preventDefault();
                setSelection(null, null, true);
            }
            return;
        }

        if (!canvasFocused) return;

        const mod = e.ctrlKey || e.metaKey;
        if (mod && e.key.toLowerCase() === 'z') {
            e.preventDefault();
            if (e.shiftKey) {
                redo();
            } else {
                undo();
            }
        } else if (mod && e.key.toLowerCase() === 'y') {
            e.preventDefault();
            redo();
        }
    }

    // Attach listeners
    rootEl.addEventListener('pointerdown', handlePointerDown);
    rootEl.addEventListener('pointermove', handlePointerMove);
    rootEl.addEventListener('pointerup', handlePointerUp);
    rootEl.addEventListener('pointercancel', handlePointerCancel);
    rootEl.addEventListener('wheel', handleWheel, { passive: false });
    rootEl.addEventListener('dragover', handleDragOver);
    rootEl.addEventListener('dragleave', handleDragLeave);
    rootEl.addEventListener('drop', handleDrop);
    document.addEventListener('keydown', handleKeyDown);

    // -----------------------------------------------------------------------
    // Internal Restore Helper (for setDag, undo, redo)
    // -----------------------------------------------------------------------
    function restoreGraphData(rawNodes, rawEdges, { autoPlaceMissing = false } = {}) {
        const nextNodes = [];
        const nextNodeMap = new Map();
        const existingIds = new Set();
        const missingPosIds = new Set();

        for (const raw of Array.isArray(rawNodes) ? rawNodes : []) {
            if (nextNodes.length >= MAX_DAG_NODES) break;
            const hadPos = hasValidPosition(raw?.position);
            const node = normalizeNodeSpec(raw, existingIds, null);
            existingIds.add(node.node_id);
            nextNodes.push(node);
            nextNodeMap.set(node.node_id, node);
            if (!hadPos) {
                missingPosIds.add(node.node_id);
            }
        }

        const nextEdges = [];
        const nextEdgeMap = new Map();
        const outCounts = new Map();

        for (const rawE of Array.isArray(rawEdges) ? rawEdges : []) {
            if (nextEdges.length >= MAX_DAG_EDGES) break;
            if (!isPlainObject(rawE)) continue;
            const from = typeof rawE.from === 'string'
                ? rawE.from.trim()
                : (typeof rawE.source === 'string' ? rawE.source.trim() : '');
            const to = typeof rawE.to === 'string'
                ? rawE.to.trim()
                : (typeof rawE.target === 'string' ? rawE.target.trim() : '');
            if (!from || !to || from === to) continue;
            if (!nextNodeMap.has(from) || !nextNodeMap.has(to)) continue;
            const key = makeEdgeKey(from, to);
            if (nextEdgeMap.has(key)) continue;
            const curOut = outCounts.get(from) || 0;
            if (curOut >= MAX_FANOUT_PER_NODE) continue;
            outCounts.set(from, curOut + 1);

            const edge = {
                from,
                to,
                condition_branch: normalizeConditionBranch(rawE),
            };
            nextEdges.push(edge);
            nextEdgeMap.set(key, edge);
        }

        if (autoPlaceMissing && missingPosIds.size > 0) {
            const layout = computeKahnLayout(nextNodes, nextEdges);
            for (const node of nextNodes) {
                if (missingPosIds.has(node.node_id)) {
                    const pos = layout.get(node.node_id);
                    if (pos) {
                        node.position = { x: pos.x, y: pos.y };
                    }
                }
            }
        }

        state.nodes = nextNodes;
        state.nodeMap = nextNodeMap;
        state.edges = nextEdges;
        state.edgeMap = nextEdgeMap;
    }

    // -----------------------------------------------------------------------
    // Public Controller API
    // -----------------------------------------------------------------------
    function setDag(dag) {
        if (state.destroyed) return;
        const src = isPlainObject(dag) ? dag : { nodes: [], edges: [] };

        state.statusMap.clear();
        state.undoStack.length = 0;
        state.redoStack.length = 0;
        state.lastCoalesceKey = null;

        restoreGraphData(src.nodes, src.edges, { autoPlaceMissing: true });

        if (isPlainObject(src.viewport)) {
            const vx = Number(src.viewport.x);
            const vy = Number(src.viewport.y);
            const vz = Number(src.viewport.zoom ?? src.viewport.scale);
            if (Number.isFinite(vx)) state.viewport.x = vx;
            if (Number.isFinite(vy)) state.viewport.y = vy;
            if (Number.isFinite(vz)) state.viewport.zoom = clamp(vz, MIN_ZOOM, MAX_ZOOM);
        }

        const prevNode = state.selectedNodeId;
        const prevEdge = state.selectedEdgeKey;
        state.selectedNodeId = null;
        state.selectedEdgeKey = null;

        renderAll();

        if (prevNode && cb.onSelectNode) cb.onSelectNode(null);
        if (prevEdge && cb.onSelectEdge) cb.onSelectEdge(null);
    }

    function computeDefaultNewNodePos() {
        if (state.nodes.length === 0) {
            return { x: LAYER_X_OFFSET, y: ROW_Y_OFFSET };
        }
        let maxX = -Infinity;
        let matchingY = ROW_Y_OFFSET;
        for (const n of state.nodes) {
            if (n.position.x > maxX) {
                maxX = n.position.x;
                matchingY = n.position.y;
            }
        }
        return {
            x: Math.round(maxX + LAYER_X_STEP),
            y: Math.round(matchingY),
        };
    }

    function addNode(nodeSpec, pos) {
        if (state.destroyed) return null;
        if (state.nodes.length >= MAX_DAG_NODES) return null;

        pushUndoSnapshot();

        const existingIds = new Set(state.nodeMap.keys());
        const targetPos = hasValidPosition(pos)
            ? { x: Math.round(Number(pos.x)), y: Math.round(Number(pos.y)) }
            : (hasValidPosition(nodeSpec?.position) ? null : computeDefaultNewNodePos());

        const node = normalizeNodeSpec(nodeSpec, existingIds, targetPos);
        state.nodes.push(node);
        state.nodeMap.set(node.node_id, node);

        const el = createNodeElement(node);
        nodeEls.set(node.node_id, el);
        nodesLayerEl.appendChild(el);
        updateEmptyHint();

        setSelection(node.node_id, null, true);
        emitChange();
        return serializeNode(node);
    }

    function updateNode(nodeId, patch) {
        if (state.destroyed) return null;
        const node = state.nodeMap.get(nodeId);
        if (!node || !isPlainObject(patch)) return null;

        pushUndoSnapshot(`updateNode:${nodeId}`);

        let geometryChanged = false;

        if (typeof patch.label === 'string') {
            node.label = patch.label.trim() || node.node_id;
        }
        if (typeof patch.node_type === 'string' && VALID_NODE_TYPES.has(patch.node_type)) {
            node.node_type = patch.node_type;
            geometryChanged = true;
        }
        if ('capability_id' in patch) {
            const rawCap = typeof patch.capability_id === 'string' ? patch.capability_id.trim() : '';
            node.capability_id = rawCap || null;
        }
        if ('config' in patch && isPlainObject(patch.config)) {
            node.config = deepClone(patch.config);
        }
        if ('input' in patch) {
            if (isPlainObject(patch.input)) {
                node.input = deepClone(patch.input);
            } else if (patch.input === null) {
                delete node.input;
            }
        }
        if ('risk_level' in patch) {
            if (typeof patch.risk_level === 'string' && patch.risk_level.trim()) {
                node.risk_level = patch.risk_level.trim().toLowerCase();
            } else {
                delete node.risk_level;
            }
        }
        if ('requires_approval' in patch) {
            if (typeof patch.requires_approval === 'boolean') {
                node.requires_approval = patch.requires_approval;
            } else if (patch.requires_approval === null) {
                delete node.requires_approval;
            }
        }
        if ('timeout_sec' in patch) {
            if (Number.isInteger(patch.timeout_sec)) {
                node.timeout_sec = patch.timeout_sec;
            } else if (patch.timeout_sec === null) {
                delete node.timeout_sec;
            }
        }
        if ('retry_policy' in patch) {
            if (isPlainObject(patch.retry_policy)) {
                node.retry_policy = deepClone(patch.retry_policy);
            } else if (patch.retry_policy === null) {
                delete node.retry_policy;
            }
        }
        if ('max_iterations' in patch) {
            if (Number.isInteger(patch.max_iterations)) {
                node.max_iterations = patch.max_iterations;
            } else if (patch.max_iterations === null) {
                delete node.max_iterations;
            }
        }
        if ('join_policy' in patch) {
            if (typeof patch.join_policy === 'string' && patch.join_policy.trim()) {
                node.join_policy = patch.join_policy.trim();
            } else if (patch.join_policy === null) {
                delete node.join_policy;
            }
        }
        if (hasValidPosition(patch.position)) {
            node.position = {
                x: Math.round(Number(patch.position.x)),
                y: Math.round(Number(patch.position.y)),
            };
            geometryChanged = true;
        }

        const el = nodeEls.get(nodeId);
        if (el) {
            updateNodeElementContent(el, node);
        }
        if (geometryChanged) {
            updateIncidentEdges(nodeId);
        }

        emitChange();
        return serializeNode(node);
    }

    function updateEdge(edgeKey, patch) {
        if (state.destroyed) return null;
        const edge = state.edgeMap.get(edgeKey);
        if (!edge || !isPlainObject(patch)) return null;

        pushUndoSnapshot(`updateEdge:${edgeKey}`);

        if ('condition_branch' in patch) {
            const raw = patch.condition_branch;
            edge.condition_branch = raw !== null && raw !== undefined && String(raw).trim() !== ''
                ? String(raw).trim()
                : null;
        }
        updateEdgeGeometry(edgeKey);
        emitChange();
        return serializeEdge(edge);
    }

    function deleteSelection() {
        if (state.destroyed) return false;

        if (state.selectedNodeId && state.nodeMap.has(state.selectedNodeId)) {
            const targetId = state.selectedNodeId;
            pushUndoSnapshot();

            state.nodes = state.nodes.filter((n) => n.node_id !== targetId);
            state.nodeMap.delete(targetId);
            state.statusMap.delete(targetId);

            const el = nodeEls.get(targetId);
            if (el) {
                el.remove();
                nodeEls.delete(targetId);
            }

            const remainingEdges = [];
            for (const edge of state.edges) {
                const key = makeEdgeKey(edge.from, edge.to);
                if (edge.from === targetId || edge.to === targetId) {
                    state.edgeMap.delete(key);
                    const rec = edgeEls.get(key);
                    if (rec) {
                        rec.group.remove();
                        edgeEls.delete(key);
                    }
                } else {
                    remainingEdges.push(edge);
                }
            }
            state.edges = remainingEdges;

            setSelection(null, null, true);
            updateEmptyHint();
            emitChange();
            return true;
        }

        if (state.selectedEdgeKey && state.edgeMap.has(state.selectedEdgeKey)) {
            const targetKey = state.selectedEdgeKey;
            pushUndoSnapshot();

            state.edges = state.edges.filter((e) => makeEdgeKey(e.from, e.to) !== targetKey);
            state.edgeMap.delete(targetKey);

            const rec = edgeEls.get(targetKey);
            if (rec) {
                rec.group.remove();
                edgeEls.delete(targetKey);
            }

            setSelection(null, null, true);
            emitChange();
            return true;
        }

        return false;
    }

    function applyHistorySnapshot(snapshot) {
        state.lastCoalesceKey = null;
        restoreGraphData(snapshot.nodes, snapshot.edges, { autoPlaceMissing: false });

        const nextNodeSel = state.selectedNodeId && state.nodeMap.has(state.selectedNodeId)
            ? state.selectedNodeId
            : null;
        const nextEdgeSel = state.selectedEdgeKey && state.edgeMap.has(state.selectedEdgeKey)
            ? state.selectedEdgeKey
            : null;

        const prevNode = state.selectedNodeId;
        const prevEdge = state.selectedEdgeKey;
        state.selectedNodeId = nextNodeSel;
        state.selectedEdgeKey = nextEdgeSel;

        renderAll();

        if (prevNode !== nextNodeSel && cb.onSelectNode) cb.onSelectNode(nextNodeSel);
        if (prevEdge !== nextEdgeSel && cb.onSelectEdge) cb.onSelectEdge(nextEdgeSel);
        emitChange();
    }

    function undo() {
        if (state.destroyed || state.undoStack.length === 0) return false;
        state.redoStack.push(captureSnapshot());
        while (state.redoStack.length > MAX_UNDO_STEPS) {
            state.redoStack.shift();
        }
        const prev = state.undoStack.pop();
        applyHistorySnapshot(prev);
        return true;
    }

    function redo() {
        if (state.destroyed || state.redoStack.length === 0) return false;
        state.undoStack.push(captureSnapshot());
        while (state.undoStack.length > MAX_UNDO_STEPS) {
            state.undoStack.shift();
        }
        const next = state.redoStack.pop();
        applyHistorySnapshot(next);
        return true;
    }

    function autoLayout() {
        if (state.destroyed || state.nodes.length === 0) return;

        pushUndoSnapshot();
        const layout = computeKahnLayout(state.nodes, state.edges);
        for (const node of state.nodes) {
            const pos = layout.get(node.node_id);
            if (pos) {
                node.position = { x: pos.x, y: pos.y };
                const el = nodeEls.get(node.node_id);
                if (el) {
                    el.style.left = `${pos.x}px`;
                    el.style.top = `${pos.y}px`;
                }
            }
        }
        updateAllEdges();
        emitChange();
    }

    function zoomIn() {
        if (state.destroyed) return;
        const rect = rootEl.getBoundingClientRect();
        const cx = (rect.width || rootEl.clientWidth || 800) / 2;
        const cy = (rect.height || rootEl.clientHeight || 500) / 2;
        zoomAtPoint(state.viewport.zoom * ZOOM_BUTTON_FACTOR, cx, cy);
    }

    function zoomOut() {
        if (state.destroyed) return;
        const rect = rootEl.getBoundingClientRect();
        const cx = (rect.width || rootEl.clientWidth || 800) / 2;
        const cy = (rect.height || rootEl.clientHeight || 500) / 2;
        zoomAtPoint(state.viewport.zoom / ZOOM_BUTTON_FACTOR, cx, cy);
    }

    function fitView() {
        if (state.destroyed) return;
        if (state.nodes.length === 0) {
            state.viewport.x = 0;
            state.viewport.y = 0;
            state.viewport.zoom = 1;
            applyViewportTransform();
            return;
        }

        let minX = Infinity;
        let minY = Infinity;
        let maxX = -Infinity;
        let maxY = -Infinity;

        for (const node of state.nodes) {
            const { width, height } = getNodeSize(node.node_id);
            minX = Math.min(minX, node.position.x);
            minY = Math.min(minY, node.position.y);
            maxX = Math.max(maxX, node.position.x + width);
            maxY = Math.max(maxY, node.position.y + height);
        }

        const cw = rootEl.clientWidth || 960;
        const ch = rootEl.clientHeight || 560;
        const pad = 48;
        const bw = Math.max(1, maxX - minX);
        const bh = Math.max(1, maxY - minY);

        const scaleX = (cw - pad * 2) / bw;
        const scaleY = (ch - pad * 2) / bh;
        const nextZoom = clamp(Math.min(scaleX, scaleY, 1.15), MIN_ZOOM, MAX_ZOOM);

        state.viewport.zoom = nextZoom;
        state.viewport.x = Math.round((cw - bw * nextZoom) / 2 - minX * nextZoom);
        state.viewport.y = Math.round((ch - bh * nextZoom) / 2 - minY * nextZoom);
        applyViewportTransform();
    }

    function setStepStatuses(statusMap) {
        if (state.destroyed) return;

        // Normalize incoming map/object cleanly into state.statusMap
        state.statusMap.clear();
        if (statusMap instanceof Map) {
            for (const [nodeId, raw] of statusMap.entries()) {
                const st = typeof raw === 'string'
                    ? raw.trim().toLowerCase()
                    : (isPlainObject(raw) && typeof raw.status === 'string' ? raw.status.trim().toLowerCase() : '');
                if (VALID_STEP_STATUS_SET.has(st)) {
                    state.statusMap.set(nodeId, st);
                }
            }
        } else if (isPlainObject(statusMap)) {
            for (const [nodeId, raw] of Object.entries(statusMap)) {
                const st = typeof raw === 'string'
                    ? raw.trim().toLowerCase()
                    : (isPlainObject(raw) && typeof raw.status === 'string' ? raw.status.trim().toLowerCase() : '');
                if (VALID_STEP_STATUS_SET.has(st)) {
                    state.statusMap.set(nodeId, st);
                }
            }
        }

        // Update DOM nodes strictly in-place (never touches viewport pan/zoom)
        for (const [nodeId, el] of nodeEls.entries()) {
            const st = state.statusMap.get(nodeId) || null;
            applyStatusClassToNodeEl(el, st);
        }

        // Update optional edge progress indicator classes in-place
        for (const [edgeKey, rec] of edgeEls.entries()) {
            const edge = state.edgeMap.get(edgeKey);
            if (!edge) continue;
            const fromSt = state.statusMap.get(edge.from);
            const toSt = state.statusMap.get(edge.to);
            const isFlowing = fromSt === 'done' && (toSt === 'running' || toSt === 'leased');
            const isTraversed = fromSt === 'done' && toSt === 'done';
            rec.group.classList.toggle('is-edge-active', isFlowing);
            rec.group.classList.toggle('is-edge-done', isTraversed);
        }
    }

    function destroy() {
        if (state.destroyed) return;
        state.destroyed = true;

        if (interaction.rafId) {
            cancelAnimationFrame(interaction.rafId);
            interaction.rafId = 0;
        }

        rootEl.removeEventListener('pointerdown', handlePointerDown);
        rootEl.removeEventListener('pointermove', handlePointerMove);
        rootEl.removeEventListener('pointerup', handlePointerUp);
        rootEl.removeEventListener('pointercancel', handlePointerCancel);
        rootEl.removeEventListener('wheel', handleWheel);
        rootEl.removeEventListener('dragover', handleDragOver);
        rootEl.removeEventListener('dragleave', handleDragLeave);
        rootEl.removeEventListener('drop', handleDrop);
        document.removeEventListener('keydown', handleKeyDown);

        nodeEls.clear();
        edgeEls.clear();
        state.nodes = [];
        state.nodeMap.clear();
        state.edges = [];
        state.edgeMap.clear();
        state.statusMap.clear();
        state.undoStack.length = 0;
        state.redoStack.length = 0;

        containerEl.textContent = '';
    }

    // Initial transform & empty state
    applyViewportTransform();
    updateEmptyHint();

    return {
        setDag,
        getDag,
        addNode,
        updateNode,
        updateEdge,
        deleteSelection,
        undo,
        redo,
        autoLayout,
        zoomIn,
        zoomOut,
        fitView,
        setStepStatuses,
        selectNode,
        selectEdge,
        getSelection: () => ({
            nodeId: state.selectedNodeId,
            edgeKey: state.selectedEdgeKey,
        }),
        canUndo: () => state.undoStack.length > 0,
        canRedo: () => state.redoStack.length > 0,
        destroy,
    };
}

export default createWorkflowCanvas;
