import DOMPurify from './vendor/dompurify.min.js';
import { PBWorkbench } from './modules/workbench_bridge.js';
import {
    initPersonaNav,
    syncPersonaNav,
    enforcePortalRouteGuard,
    resolveEffectiveRole,
    getPersonaDefaultRoute,
    getPersonaLabel,
    getEffectiveProjectMembershipRole,
    expandMoreNavIfContainsActive
} from './modules/persona_nav.js?v=3.5.0';
import { getLocale, setLocale } from './modules/i18n.js';

const PB_MODULE_VERSION = '3.5.0';

async function copyTextToClipboard(text, containerEl = null) {
    const str = String(text ?? '');
    if (window.isSecureContext && navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
        try {
            await navigator.clipboard.writeText(str);
            return true;
        } catch (_) { /* fall through to execCommand */ }
    }
    // Top-layer dialog safe fallback: append inside open <dialog> if any!
    const host = (containerEl && containerEl.isConnected ? containerEl : null)
        || document.querySelector('dialog[open]')
        || document.body;
    if (!host) return false;
    const ta = document.createElement('textarea');
    ta.value = str;
    ta.setAttribute('readonly', '');
    ta.style.position = 'fixed';
    ta.style.top = '0';
    ta.style.left = '-9999px';
    ta.style.opacity = '0';
    host.appendChild(ta);
    const prevFocus = document.activeElement;
    let ok = false;
    try {
        ta.focus({ preventScroll: true });
        ta.select();
        ta.setSelectionRange(0, str.length);
        ok = document.execCommand('copy');
    } catch (_) {
        ok = false;
    } finally {
        ta.remove();
        if (prevFocus && typeof prevFocus.focus === 'function' && prevFocus.isConnected) {
            try { prevFocus.focus({ preventScroll: true }); } catch (_) {}
        }
    }
    return ok;
}

PBWorkbench.copyText = copyTextToClipboard;

export { PBWorkbench, DOMPurify };
export const getContext = () => PBWorkbench.getContext();
export const getAccount = () => PBWorkbench.getAccount();
export const escapeHTML = (str) => PBWorkbench.escapeHTML(str);
export const showToast = (msg, type = 'info', durationMs = 4500) => PBWorkbench.showToast(msg, type, durationMs);
export const confirmAction = (opts) => PBWorkbench.confirmAction(opts);
export const apiFetch = (url, options = {}) => PBWorkbench.apiFetch(url, options);
export const registerRoutes = (routeDefs) => PBWorkbench.registerRoutes(routeDefs);
export const registerTabHooks = (tabId, onActivateFn) => PBWorkbench.registerTabHooks(tabId, onActivateFn);

function bootWorkbenchApp() {
    // =========================================================================
    // 1. Safe Storage & Authenticated Fetch Wrapper (HttpOnly Cookie Session)
    // =========================================================================
    function createSafeStorage(backingStore) {
        return {
            _fallback: {},
            getItem(key) {
                try {
                    return backingStore.getItem(key);
                } catch (_) {
                    return Object.prototype.hasOwnProperty.call(this._fallback, key)
                        ? this._fallback[key]
                        : null;
                }
            },
            setItem(key, value) {
                try {
                    backingStore.setItem(key, value);
                } catch (_) {
                    this._fallback[key] = String(value);
                }
            },
            removeItem(key) {
                try {
                    backingStore.removeItem(key);
                } catch (_) {
                    delete this._fallback[key];
                }
            }
        };
    }

    const safeStorage = createSafeStorage(window.localStorage);
    const safeSessionStorage = createSafeStorage(window.sessionStorage);
    const localStorage = safeStorage;

    // Session tokens rely on HttpOnly cookies (`credentials: 'same-origin'`).
    // Only manually entered PAT/API keys are held transiently in memory (never persisted to localStorage).
    let manualBearerToken = '';
    localStorage.removeItem('pb_auth_token');
    safeSessionStorage.removeItem('pb_auth_token');

    function getStoredToken() {
        return manualBearerToken || '';
    }

    function setStoredToken(token, { cookieSessionActive = false } = {}) {
        localStorage.removeItem('pb_auth_token');
        safeSessionStorage.removeItem('pb_auth_token');
        if (token && !cookieSessionActive) {
            manualBearerToken = String(token).trim();
        } else {
            manualBearerToken = '';
        }
    }

    const originalFetch = window.fetch.bind(window);
    window.fetch = async function (url, options = {}) {
        const nextOptions = { ...options };
        if (!nextOptions.credentials) {
            nextOptions.credentials = 'same-origin';
        }
        const token = getStoredToken();
        if (token) {
            if (nextOptions.headers instanceof Headers) {
                if (!nextOptions.headers.has('Authorization')) {
                    nextOptions.headers.set('Authorization', `Bearer ${token}`);
                }
            } else {
                const headers = { ...(nextOptions.headers || {}) };
                if (!headers['Authorization'] && !headers['authorization']) {
                    headers['Authorization'] = `Bearer ${token}`;
                }
                nextOptions.headers = headers;
            }
        }
        return originalFetch(url, nextOptions);
    };

    function toDisplayText(val, fallback = '') {
        if (val === null || val === undefined) return fallback;
        if (typeof val === 'string' || typeof val === 'number' || typeof val === 'boolean') {
            return String(val);
        }
        if (Array.isArray(val)) {
            const joined = val.map(item => toDisplayText(item, '')).filter(Boolean).join(', ');
            return joined || fallback;
        }
        if (typeof val === 'object') {
            const preferred = [
                val.label,
                val.qualified_name,
                val.name,
                val.title,
                val.backend,
                val.device_str,
                val.device,
                val.engine,
                val.provider,
                val.id,
                val.doc_key,
                val.heading_breadcrumb,
                val.detail,
                val.message
            ].find(v => v !== undefined && v !== null && v !== '');
            if (preferred !== undefined) {
                return toDisplayText(preferred, fallback);
            }
            const entries = Object.entries(val)
                .filter(([, v]) => v !== undefined && v !== null && v !== '')
                .slice(0, 6)
                .map(([k, v]) => `${k}: ${typeof v === 'object' ? JSON.stringify(v) : String(v)}`);
            if (entries.length > 0) return entries.join(', ');
            try {
                return JSON.stringify(val);
            } catch (_) {
                return fallback;
            }
        }
        return String(val);
    }

    function formatEpochTimestamp(val, fallback = 'N/A', dateOnly = false) {
        if (val === null || val === undefined || val === '' || val === 0 || val === '0') {
            return fallback;
        }
        const raw = Number(val);
        const dt = Number.isFinite(raw)
            ? new Date(raw > 1e11 ? raw : raw * 1000)
            : new Date(val);
        if (Number.isNaN(dt.getTime())) return fallback;
        return dateOnly ? dt.toLocaleDateString() : dt.toLocaleString();
    }

    function formatDetailsSummary(details) {
        if (details === null || details === undefined || details === '') return '-';
        let obj = details;
        if (typeof details === 'string') {
            const trimmed = details.trim();
            if (!trimmed) return '-';
            if (trimmed.startsWith('{') || trimmed.startsWith('[')) {
                try {
                    obj = JSON.parse(trimmed);
                } catch (_) {
                    return trimmed;
                }
            } else {
                return trimmed;
            }
        }
        if (Array.isArray(obj)) {
            return toDisplayText(obj, '-');
        }
        if (obj && typeof obj === 'object') {
            const pairs = Object.entries(obj)
                .filter(([, v]) => v !== undefined && v !== null && v !== '')
                .map(([k, v]) => `${k}=${typeof v === 'object' ? toDisplayText(v, JSON.stringify(v)) : String(v)}`);
            return pairs.length > 0 ? pairs.join(', ') : '-';
        }
        return String(obj);
    }

    async function extractErrorMessage(res, fallback = 'Request failed.') {
        try {
            const data = await res.json();
            if (Array.isArray(data?.detail)) {
                return data.detail.map(item => item.msg || toDisplayText(item)).join('; ');
            }
            if (data?.detail) return toDisplayText(data.detail, fallback);
            if (data?.message) return toDisplayText(data.message, fallback);
        } catch (_) {
            // Ignore non-JSON error body
        }
        return fallback;
    }

    function sha256Hex(input) {
        const bytes = new TextEncoder().encode(String(input ?? ''));
        const k = [
            0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
            0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
            0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
            0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
            0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
            0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
            0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
            0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2
        ];
        const h = [0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19];
        const bitLen = bytes.length * 8;
        const paddedLen = Math.ceil((bytes.length + 9) / 64) * 64;
        const padded = new Uint8Array(paddedLen);
        padded.set(bytes);
        padded[bytes.length] = 0x80;
        const view = new DataView(padded.buffer);
        view.setUint32(paddedLen - 8, Math.floor(bitLen / 0x100000000), false);
        view.setUint32(paddedLen - 4, bitLen >>> 0, false);

        const w = new Uint32Array(64);
        const rotr = (x, n) => (x >>> n) | (x << (32 - n));
        for (let offset = 0; offset < paddedLen; offset += 64) {
            for (let i = 0; i < 16; i++) {
                w[i] = view.getUint32(offset + i * 4, false);
            }
            for (let i = 16; i < 64; i++) {
                const s0 = rotr(w[i - 15], 7) ^ rotr(w[i - 15], 18) ^ (w[i - 15] >>> 3);
                const s1 = rotr(w[i - 2], 17) ^ rotr(w[i - 2], 19) ^ (w[i - 2] >>> 10);
                w[i] = (w[i - 16] + s0 + w[i - 7] + s1) >>> 0;
            }
            let [a, b, c, d, e, f, g, hh] = h;
            for (let i = 0; i < 64; i++) {
                const S1 = rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25);
                const ch = (e & f) ^ ((~e) & g);
                const temp1 = (hh + S1 + ch + k[i] + w[i]) >>> 0;
                const S0 = rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22);
                const maj = (a & b) ^ (a & c) ^ (b & c);
                const temp2 = (S0 + maj) >>> 0;
                hh = g; g = f; f = e; e = (d + temp1) >>> 0;
                d = c; c = b; b = a; a = (temp1 + temp2) >>> 0;
            }
            h[0] = (h[0] + a) >>> 0; h[1] = (h[1] + b) >>> 0; h[2] = (h[2] + c) >>> 0; h[3] = (h[3] + d) >>> 0;
            h[4] = (h[4] + e) >>> 0; h[5] = (h[5] + f) >>> 0; h[6] = (h[6] + g) >>> 0; h[7] = (h[7] + hh) >>> 0;
        }
        return h.map(v => v.toString(16).padStart(8, '0')).join('');
    }

    function sanitizeProjectDbName(projectId) {
        const raw = (projectId || 'default').trim() || 'default';
        let cleanProj = raw.toLowerCase().replace(/[^a-z0-9_]/g, '_').replace(/^_+|_+$/g, '');
        if (!cleanProj) cleanProj = 'proj';
        cleanProj = cleanProj.slice(0, 36).replace(/_+$/g, '') || 'proj';
        const hash8 = sha256Hex(raw).slice(0, 8);
        let dbName = `pb_proj_${cleanProj}_${hash8}`;
        if (dbName.length > 60) dbName = dbName.slice(0, 60);
        return dbName;
    }

    function sanitizeBranchSchemaName(branchName, rootBranch = 'main') {
        const effRoot = (rootBranch || 'main').trim() || 'main';
        const rawBranch = (branchName || '').trim();
        if (!rawBranch || rawBranch === effRoot) return 'pb_root';
        let cleanBranch = rawBranch.toLowerCase().replace(/[^a-z0-9_]/g, '_').replace(/^_+|_+$/g, '');
        if (!cleanBranch) cleanBranch = 'branch';
        cleanBranch = cleanBranch.slice(0, 36).replace(/_+$/g, '') || 'branch';
        const hash8 = sha256Hex(rawBranch).slice(0, 8);
        let schemaName = `pb_br_${cleanBranch}_${hash8}`;
        if (schemaName.length > 60) schemaName = schemaName.slice(0, 60);
        return schemaName;
    }

    // =========================================================================
    // 2. DOM References
    // =========================================================================
    const dashboardContainer = document.querySelector('.dashboard-container');
    const btnToggleSidebar = document.getElementById('btnToggleSidebar');
    const breadcrumbDomainLink = document.getElementById('breadcrumbDomainLink');
    const breadcrumbPageLink = document.getElementById('breadcrumbPageLink');
    const activeRoutePathBadge = document.getElementById('activeRoutePathBadge');
    const btnCopyRouteUrl = document.getElementById('btnCopyRouteUrl');
    const domainSubnavBar = document.getElementById('domainSubnavBar');
    const domainSubnavList = document.getElementById('domainSubnavList');
    const gesContextBar = document.getElementById('gesContextBar');
    const globalLocaleSwitch = document.getElementById('globalLocaleSwitch');
    const backendStatus = document.getElementById('backendStatus');
    const headerHardwareBadge = document.getElementById('headerHardwareBadge');
    const btnThemeToggle = document.getElementById('btnThemeToggle');

    // Workspace context bar
    const currentProjectSelect = document.getElementById('currentProject');
    const sourceSelectorContainer = document.getElementById('sourceSelectorContainer');
    const currentSourceSelect = document.getElementById('currentSource');
    const currentBranchSelect = document.getElementById('currentBranch');
    const branchSelectorContainer = document.getElementById('branchSelectorContainer');
    const btnAddProject = document.getElementById('btnAddProject');
    const btnOpenCommandPalette = document.getElementById('btnOpenCommandPalette');
    const gesGatewayHealthPill = document.getElementById('gesGatewayHealthPill');
    const gesGatewayHealthLabel = document.getElementById('gesGatewayHealthLabel');

    // User profile header widget & avatar dropdown
    const userProfileWidget = document.getElementById('userProfileWidget');
    const gesAvatarMenuBtn = document.getElementById('gesAvatarMenuBtn');
    const gesAvatarMenu = document.getElementById('gesAvatarMenu');
    const gesAvatarDisplayName = document.getElementById('gesAvatarDisplayName');
    const gesAvatarRoleBadge = document.getElementById('gesAvatarRoleBadge');
    const userAvatarInitials = document.getElementById('userAvatarInitials');
    const userProfileName = document.getElementById('userProfileName');
    const userProfileRole = document.getElementById('userProfileRole');
    const currentUser = document.getElementById('currentUser');
    const btnQuickProfile = document.getElementById('btnQuickProfile');
    const btnLogout = document.getElementById('btnLogout');

    // Auth Gate Elements
    const loginScreen = document.getElementById('loginScreen');
    const loginHeader = document.getElementById('loginHeader');
    const authModeTabsContainer = document.getElementById('authModeTabs');
    const tabAuthPassword = document.getElementById('tabAuthPassword');
    const tabAuthToken = document.getElementById('tabAuthToken');
    const tabAuthRegister = document.getElementById('tabAuthRegister');
    const authModePasswordPane = document.getElementById('authModePasswordPane');
    const authModeTokenPane = document.getElementById('authModeTokenPane');
    const authModeRegisterPane = document.getElementById('authModeRegisterPane');
    const loginError = document.getElementById('loginError');
    const loginErrorMsg = document.getElementById('loginErrorMsg');
    const loginSuccess = document.getElementById('loginSuccess');
    const loginSuccessMsg = document.getElementById('loginSuccessMsg');

    const passwordLoginForm = document.getElementById('passwordLoginForm');
    const loginIdentifier = document.getElementById('loginIdentifier');
    const loginPassword = document.getElementById('loginPassword');
    const loginRememberMe = document.getElementById('loginRememberMe');
    const loginForgotPasswordBtn = document.getElementById('loginForgotPasswordBtn');
    const btnPasswordLoginSubmit = document.getElementById('btnPasswordLoginSubmit');

    const loginResetPanel = document.getElementById('loginResetPanel');
    const loginResetForm = document.getElementById('loginResetForm');
    const loginResetIdentifier = document.getElementById('loginResetIdentifier');
    const loginResetCode = document.getElementById('loginResetCode');
    const loginResetNewPassword = document.getElementById('loginResetNewPassword');
    const loginResetConfirmPassword = document.getElementById('loginResetConfirmPassword');
    const loginResetTogglePw = document.getElementById('loginResetTogglePw');
    const loginResetSubmitBtn = document.getElementById('loginResetSubmitBtn');
    const loginResetBackBtn = document.getElementById('loginResetBackBtn');

    const loginForm = document.getElementById('loginForm');
    const loginToken = document.getElementById('loginToken');
    const btnLoginSubmit = document.getElementById('btnLoginSubmit');

    const registerForm = document.getElementById('registerForm');
    const regUsername = document.getElementById('regUsername');
    const regDisplayName = document.getElementById('regDisplayName');
    const regEmail = document.getElementById('regEmail');
    const regPassword = document.getElementById('regPassword');
    const btnRegisterSubmit = document.getElementById('btnRegisterSubmit');

    // Navigation & Tabs
    const tabLinks = document.querySelectorAll('.menu-link');
    const tabContents = document.querySelectorAll('.tab-content');
    const btnTabAuth = document.getElementById('btnTabAuth');
    const btnTabAdminGateway = document.getElementById('btnTabAdminGateway');
    const btnTabPmTeam = document.getElementById('btnTabPmTeam');
    const btnTabAuditConsole = document.getElementById('btnTabAuditConsole');
    const btnTabOnboarding = document.getElementById('btnTabOnboarding');
    const btnTabWorkflows = document.getElementById('btnTabWorkflows');
    const btnTabProfile = document.getElementById('btnTabProfile');

    // Overview Dashboard
    const gesHomePanel = document.getElementById('gesHomePanel');
    const securitySeedBanner = document.getElementById('securitySeedBanner');
    const btnBannerSetPassword = document.getElementById('btnBannerSetPassword');
    const totalMemories = document.getElementById('totalMemories');
    const totalFacts = document.getElementById('totalFacts');
    const statActivePlugins = document.getElementById('statActivePlugins');
    const statComputeBackend = document.getElementById('statComputeBackend');
    const hwDashOcrDevice = document.getElementById('hwDashOcrDevice');
    const hwDashGraphBackend = document.getElementById('hwDashGraphBackend');
    const hwDashAccelerators = document.getElementById('hwDashAccelerators');
    const hwDashLocalAi = document.getElementById('hwDashLocalAi');
    const sectorCounts = document.getElementById('sectorCounts');
    const activeTags = document.getElementById('activeTags');
    const btnDeleteAll = document.getElementById('btnDeleteAll');

    // Memories & Docs
    const newMemoryContent = document.getElementById('newMemoryContent');
    const newMemoryTags = document.getElementById('newMemoryTags');
    const btnSaveMemory = document.getElementById('btnSaveMemory');
    const btnRefreshHistory = document.getElementById('btnRefreshHistory');
    const memoryFilterInput = document.getElementById('memoryFilterInput');
    const memoriesFeed = document.getElementById('memoriesFeed');

    const docUploadFile = document.getElementById('docUploadFile');
    const docUploadTags = document.getElementById('docUploadTags');
    const docUploadScope = document.getElementById('docUploadScope');
    const docUploadRole = document.getElementById('docUploadRole');
    const docOcrEngine = document.getElementById('docOcrEngine');
    const docOcrDevice = document.getElementById('docOcrDevice');
    const btnUploadDoc = document.getElementById('btnUploadDoc');
    const uploadStatusText = document.getElementById('uploadStatusText');
    const uploadDropzone = document.getElementById('uploadDropzone');
    const btnRefreshDocs = document.getElementById('btnRefreshDocs');
    const ingestedDocsList = document.getElementById('ingestedDocsList');
    const activeTenantStorageHint = document.getElementById('activeTenantStorageHint');

    // Projects, Databases & Topology Explorer
    const btnRefreshTopology = document.getElementById('btnRefreshTopology');
    const topoMasterDb = document.getElementById('topoMasterDb');
    const topoMasterMeta = document.getElementById('topoMasterMeta');
    const topoProjectDbCount = document.getElementById('topoProjectDbCount');
    const topoBranchSchemaCount = document.getElementById('topoBranchSchemaCount');
    const projectProvisionCard = document.getElementById('projectProvisionCard');
    const regProjectIdInput = document.getElementById('regProjectId');
    const regDbNamePreview = document.getElementById('regDbNamePreview');

    // Search
    const searchQuery = document.getElementById('searchQuery');
    const btnSearch = document.getElementById('btnSearch');
    const searchScopeControls = document.getElementById('searchScopeControls');
    const searchIncludeSharedDocs = document.getElementById('searchIncludeSharedDocs');
    const searchRelationDepth = document.getElementById('searchRelationDepth');
    const searchResults = document.getElementById('searchResults');
    const searchActiveAiBadge = document.getElementById('searchActiveAiBadge');

    // PM Copilot
    const docType = document.getElementById('docType');
    const copilotPrompt = document.getElementById('copilotPrompt');
    const btnGenerateDoc = document.getElementById('btnGenerateDoc');
    const copilotResults = document.getElementById('copilotResults');
    const generatedDocContent = document.getElementById('generatedDocContent');
    const docSourcesFeed = document.getElementById('docSourcesFeed');
    const btnCopyDoc = document.getElementById('btnCopyDoc');
    const copilotActiveAiBadge = document.getElementById('copilotActiveAiBadge');

    // Dead legacy #mcpTab DOM refs removed (MCP setup unified under /app/onboarding)

    // Code Graph
    const cgProjectSelect = document.getElementById('cgProjectSelect');
    const cgSearchInput = document.getElementById('cgSearchInput');
    const cgKindSelect = document.getElementById('cgKindSelect');
    const cgRelationDepthSelect = document.getElementById('cgRelationDepthSelect');
    const btnLoadCodeGraph = document.getElementById('btnLoadCodeGraph');
    const graphLayout = document.getElementById('graphLayout');
    const graphContainer = document.getElementById('graphContainer');
    const graphHudCount = document.getElementById('graphHudCount');
    const btnGraphZoomIn = document.getElementById('btnGraphZoomIn');
    const btnGraphZoomOut = document.getElementById('btnGraphZoomOut');
    const btnGraphFit = document.getElementById('btnGraphFit');
    const btnGraphPhysics = document.getElementById('btnGraphPhysics');
    const btnGraphFullscreen = document.getElementById('btnGraphFullscreen');
    const btnCloseNodeDetails = document.getElementById('btnCloseNodeDetails');
    const graphLoader = document.getElementById('graphLoader');
    const graphEmptyState = document.getElementById('graphEmptyState');
    const nodeDetailsPanel = document.getElementById('nodeDetailsPanel');
    const ndName = document.getElementById('ndName');
    const ndKind = document.getElementById('ndKind');
    const ndSourceRow = document.getElementById('ndSourceRow');
    const ndSourceId = document.getElementById('ndSourceId');
    const ndFilePath = document.getElementById('ndFilePath');
    const ndLines = document.getElementById('ndLines');
    const ndSignature = document.getElementById('ndSignature');
    const ndDocstring = document.getElementById('ndDocstring');
    const ndLineRow = document.getElementById('ndLineRow');
    const ndSignatureRow = document.getElementById('ndSignatureRow');
    const ndDocstringRow = document.getElementById('ndDocstringRow');

    // Branch Diff
    const diffBaseProject = document.getElementById('diffBaseProject');
    const diffTargetProject = document.getElementById('diffTargetProject');
    const btnCompareVersions = document.getElementById('btnCompareVersions');
    const diffResultsArea = document.getElementById('diffResultsArea');
    const diffCountAdded = document.getElementById('diffCountAdded');
    const diffCountDeleted = document.getElementById('diffCountDeleted');
    const diffCountModified = document.getElementById('diffCountModified');
    const diffCgList = document.getElementById('diffCgList');
    const diffOmList = document.getElementById('diffOmList');

    // Unified KB & Traceability
    const kbLayoutPanel = document.getElementById('kbLayoutPanel');
    const btnKbAutoDiscover = document.getElementById('btnKbAutoDiscover');
    const btnKbAddLayoutRow = document.getElementById('btnKbAddLayoutRow');
    const btnKbSaveLayout = document.getElementById('btnKbSaveLayout');
    const kbPreserveDocFolders = document.getElementById('kbPreserveDocFolders');
    const kbSkipHeavyOcr = document.getElementById('kbSkipHeavyOcr');
    const kbLayoutStatusHint = document.getElementById('kbLayoutStatusHint');
    const kbLayoutTableBody = document.getElementById('kbLayoutTableBody');
    const kbWorkspacePath = document.getElementById('kbWorkspacePath');
    const kbBranchInput = document.getElementById('kbBranchInput');
    const kbDeviceSelect = document.getElementById('kbDeviceSelect');
    const kbWorkersInput = document.getElementById('kbWorkersInput');
    const btnRunBuildKb = document.getElementById('btnRunBuildKb');
    const btnScanKbFolderRag = document.getElementById('btnScanKbFolderRag');
    const kbBuildJobsBar = document.getElementById('kbBuildJobsBar');
    const kbBuildResult = document.getElementById('kbBuildResult');
    const btnRefreshKbCoverage = document.getElementById('btnRefreshKbCoverage');
    const kbCoveragePanel = document.getElementById('kbCoveragePanel');
    const kbTraceTarget = document.getElementById('kbTraceTarget');
    const btnRunKbTrace = document.getElementById('btnRunKbTrace');
    const kbTraceResults = document.getElementById('kbTraceResults');

    // Hardware Telemetry (shared by loadHardwareStatus)
    const hardwareDetailGrid = document.getElementById('hardwareDetailGrid');

    // Dead legacy #pluginsTab and #v3TestingTab DOM refs removed

    // Profile & API Keys
    const profileForm = document.getElementById('profileForm');
    const profileUsername = document.getElementById('profileUsername');
    const profileRoleBadge = document.getElementById('profileRoleBadge');
    const profileDisplayName = document.getElementById('profileDisplayName');
    const profileEmail = document.getElementById('profileEmail');
    const profileAllowedProjects = document.getElementById('profileAllowedProjects');
    const btnSaveProfile = document.getElementById('btnSaveProfile');

    const changePasswordForm = document.getElementById('changePasswordForm');
    const currentPasswordInput = document.getElementById('currentPasswordInput');
    const newPasswordInput = document.getElementById('newPasswordInput');
    const revokeOtherSessionsCheck = document.getElementById('revokeOtherSessionsCheck');
    const btnChangePassword = document.getElementById('btnChangePassword');

    const createApiKeyForm = document.getElementById('createApiKeyForm');
    const apiKeyName = document.getElementById('apiKeyName');
    const apiKeyExpiryDays = document.getElementById('apiKeyExpiryDays');
    const apiKeyRoleScope = document.getElementById('apiKeyRoleScope');
    const apiKeyAllowedProjects = document.getElementById('apiKeyAllowedProjects');
    const apiKeyAllowedTools = document.getElementById('apiKeyAllowedTools');
    const btnCreateApiKey = document.getElementById('btnCreateApiKey');
    const personalApiKeysList = document.getElementById('personalApiKeysList');
    const btnRevokeOtherSessions = document.getElementById('btnRevokeOtherSessions');
    const activeSessionsList = document.getElementById('activeSessionsList');

    // Dead legacy #authAdminTab DOM handlers removed (IAM unified under /app/pm/team and /app/admin/audit)

    // Native Dialogs & Popover Toast Containers
    const confirmDialog = document.getElementById('confirmDialog');
    const confirmDialogTitle = document.getElementById('confirmDialogTitle');
    const confirmDialogMessage = document.getElementById('confirmDialogMessage');
    const confirmDialogSubmit = document.getElementById('confirmDialogSubmit');

    const newProjectDialog = document.getElementById('newProjectDialog');
    const newProjectDialogForm = document.getElementById('newProjectDialogForm');
    const dialogProjectId = document.getElementById('dialogProjectId');
    const dialogProjectName = document.getElementById('dialogProjectName');
    const dialogProjectDesc = document.getElementById('dialogProjectDesc');

    const newBranchSchemaDialog = document.getElementById('newBranchSchemaDialog');
    const newBranchSchemaForm = document.getElementById('newBranchSchemaForm');
    const newBranchSchemaProjectHint = document.getElementById('newBranchSchemaProjectHint');
    const branchDialogProjectId = document.getElementById('branchDialogProjectId');
    const branchDialogName = document.getElementById('branchDialogName');
    const branchDialogBase = document.getElementById('branchDialogBase');
    const branchDialogSchemaPreview = document.getElementById('branchDialogSchemaPreview');
    const btnCancelBranchDialog = document.getElementById('btnCancelBranchDialog');
    const btnSubmitBranchDialog = document.getElementById('btnSubmitBranchDialog');

    const secretRevealDialog = document.getElementById('secretRevealDialog');
    const secretRevealTitle = document.getElementById('secretRevealTitle');
    const secretRevealSubtitle = document.getElementById('secretRevealSubtitle');
    const secretRevealValue = document.getElementById('secretRevealValue');
    const btnCopySecretReveal = document.getElementById('btnCopySecretReveal');

    const commandPaletteDialog = document.getElementById('commandPaletteDialog');
    const commandPaletteInput = document.getElementById('commandPaletteInput');
    const commandPaletteResults = document.getElementById('commandPaletteResults');

    // AI & LLM Settings Dialog (legacy #aiSettingsTab removed; redirected to /app/admin/gateway)
    const aiSettingsDialog = document.getElementById('aiSettingsDialog');
    const aiSettingsStatusBanner = document.getElementById('aiSettingsStatusBanner');
    const btnRefreshAiProbe = document.getElementById('btnRefreshAiProbe');
    const aiProviderSelect = document.getElementById('aiProviderSelect');
    const ollamaModelSuggestions = document.getElementById('ollamaModelSuggestions');
    const aiSettingsTestOutput = document.getElementById('aiSettingsTestOutput');
    const btnCancelAiSettings = document.getElementById('btnCancelAiSettings');
    const btnTestAiSettings = document.getElementById('btnTestAiSettings');
    const btnSaveAiSettings = document.getElementById('btnSaveAiSettings');

    // Multi-Source Hub & Cross-Source Relations (/app/workspace/sources)
    const sourcesHubProjectBadge = document.getElementById('sourcesHubProjectBadge');
    const btnRefreshSourcesHub = document.getElementById('btnRefreshSourcesHub');
    const registerSourceForm = document.getElementById('registerSourceForm');
    const regSourceId = document.getElementById('regSourceId');
    const regSourceDisplayName = document.getElementById('regSourceDisplayName');
    const regSourceType = document.getElementById('regSourceType');
    const regSourceVersion = document.getElementById('regSourceVersion');
    const btnRegisterSourceSubmit = document.getElementById('btnRegisterSourceSubmit');
    const sourcesHubList = document.getElementById('sourcesHubList');

    const bindSharedDocForm = document.getElementById('bindSharedDocForm');
    const bindSharedDocKey = document.getElementById('bindSharedDocKey');
    const bindSharedTargetSource = document.getElementById('bindSharedTargetSource');
    const bindSharedRole = document.getElementById('bindSharedRole');
    const btnBindSharedDoc = document.getElementById('btnBindSharedDoc');
    const sharedDocBindingsList = document.getElementById('sharedDocBindingsList');

    const btnRunAutoLinkSources = document.getElementById('btnRunAutoLinkSources');
    const createRelationForm = document.getElementById('createRelationForm');
    const relSrcSource = document.getElementById('relSrcSource');
    const relTypeSelect = document.getElementById('relTypeSelect');
    const relDstSource = document.getElementById('relDstSource');
    const relContractKey = document.getElementById('relContractKey');
    const btnCreateRelationSubmit = document.getElementById('btnCreateRelationSubmit');
    const relFilterStatus = document.getElementById('relFilterStatus');
    const relFilterType = document.getElementById('relFilterType');
    const relFilterText = document.getElementById('relFilterText');
    const crossSourceRelationsList = document.getElementById('crossSourceRelationsList');

    const upgradeSourceDialog = document.getElementById('upgradeSourceDialog');
    const upgradeSourceDialogHint = document.getElementById('upgradeSourceDialogHint');
    const upgradeSourceForm = document.getElementById('upgradeSourceForm');
    const upgradeSourceTargetId = document.getElementById('upgradeSourceTargetId');
    const upgradeSourceToVersion = document.getElementById('upgradeSourceToVersion');
    const upgradeSourceMode = document.getElementById('upgradeSourceMode');
    const upgradeSourceBranch = document.getElementById('upgradeSourceBranch');
    const btnCancelUpgradeSource = document.getElementById('btnCancelUpgradeSource');
    const btnSubmitUpgradeSource = document.getElementById('btnSubmitUpgradeSource');

    const toastRegion = document.getElementById('toastRegion');
    const srAnnouncer = document.getElementById('srAnnouncer');

    // =========================================================================
    // 3. Application State & Canonical Route Table (History API)
    // =========================================================================
    let activeUser = 'default';
    let activeSource = '';
    let projectGroups = {};
    let lastTopologyData = null;
    let topologyProjectsMap = {};
    let sourcesHubSourcesCache = [];
    let sourcesHubRelationsCache = [];
    let currentAccount = null;
    let userRole = 'reader';
    let isInitialized = false;
    let listenersBound = false;
    let allowRegistrationConfig = false;
    let pendingNextUrl = '';

    let loadedMemories = [];
    let lastHardwareStatus = null;
    let currentAiSettings = null;
    let cgNetwork = null;
    let cgNodesDataSet = null;
    let cgEdgesDataSet = null;
    let cgPreviewMode = false;
    let graphBuilderModPromise = null;
    let graphBuilderMod = null;
    let cgNodesList = [];
    let cgEdgesList = [];
    let cgPhysicsEnabled = false;
    let cgPendingStabilizeHandler = null;
    let cgResizeObserver = null;
    let cgResizeTimer = null;
    const pendingToasts = [];

    const DOMAINS = {
        workspace: { slug: 'workspace', label: 'Workspace', defaultPath: '/app/overview' },
        ba: { slug: 'ba', label: 'BA & Specs', defaultPath: '/app/ba/workspace' },
        delivery: { slug: 'delivery', label: 'Delivery & AI Learning', defaultPath: '/app/pm/release-hub' },
        graph: { slug: 'graph', label: 'Code & Knowledge', defaultPath: '/app/graph/explorer' },
        platform: { slug: 'platform', label: 'Platform & QA', defaultPath: '/app/qa/workbench' },
        settings: { slug: 'settings', label: 'Settings & IAM', defaultPath: '/app/settings/profile' },
        portal: { slug: 'portal', label: 'Client Portal', defaultPath: '/app/portal' }
    };

    const DOMAIN_DEFAULT_ROUTE = {
        Workspace: '/app/overview',
        'BA & Specs': '/app/ba/workspace',
        'Delivery & AI Learning': '/app/pm/release-hub',
        'Code & Knowledge': '/app/graph/explorer',
        'Platform & QA': '/app/qa/workbench',
        'Settings & IAM': '/app/settings/profile',
        'Client Portal': '/app/portal'
    };

    const ROUTES = [
        { path: '/app/overview', tabId: 'dashboardTab', title: 'Overview', icon: 'fa-gauge-high', domainSlug: 'workspace', domainLabel: 'Workspace' },
        { path: '/app/onboarding', tabId: 'onboardingHubTab', title: 'Onboarding & Client Kit', icon: 'fa-graduation-cap', domainSlug: 'workspace', domainLabel: 'Workspace', requiredCapabilities: ['onboarding:read'], denyPersonas: ['auditor'], allowEmptyCapsPersonas: ['developer', 'ba', 'pm', 'qc', 'tech_lead', 'trainee'], modulePath: './modules/onboarding_hub.js' },
        { path: '/app/copilot', tabId: 'copilotTab', title: 'Workspace Copilot', icon: 'fa-sparkles', domainSlug: 'workspace', domainLabel: 'Workspace', modulePath: './modules/pm_copilot.js' },
        { path: '/app/docs', tabId: 'docHubTab', title: 'Document Hub', icon: 'fa-file-lines', domainSlug: 'workspace', domainLabel: 'Workspace', modulePath: './modules/doc_hub.js' },
        { path: '/app/workspace/projects', tabId: 'projectRegistryTab', title: 'Projects & Databases', icon: 'fa-folder-tree', domainSlug: 'workspace', domainLabel: 'Workspace' },
        { path: '/app/workspace/sources', tabId: 'sourcesHubTab', title: 'Sources & Relations', icon: 'fa-sitemap', domainSlug: 'workspace', domainLabel: 'Workspace' },
        { path: '/app/workspace/memories', tabId: 'memoriesTab', title: 'Memories & Docs', icon: 'fa-layer-group', domainSlug: 'workspace', domainLabel: 'Workspace', hiddenFromNav: true, redirectTo: '/app/docs' },
        { path: '/app/workspace/search', tabId: 'searchTab', title: 'Semantic Search', icon: 'fa-magnifying-glass', domainSlug: 'workspace', domainLabel: 'Workspace', hiddenFromNav: true, redirectTo: '/app/copilot' },

        { path: '/app/ba/workspace', tabId: 'baWorkspaceTab', title: 'BA Workspace', icon: 'fa-list-check', domainSlug: 'ba', domainLabel: 'BA & Specs', modulePath: './modules/ba_workspace.js' },
        { path: '/app/ba/rtm', tabId: 'baRtmTab', title: 'RTM Matrix', icon: 'fa-table-cells', domainSlug: 'ba', domainLabel: 'BA & Specs', modulePath: './modules/ba_rtm.js' },
        { path: '/app/ba/spec-studio', tabId: 'baSpecStudioTab', title: 'Spec Studio', icon: 'fa-compass-drafting', domainSlug: 'ba', domainLabel: 'BA & Specs', modulePath: './modules/spec_studio.js' },

        { path: '/app/pm/release-hub', tabId: 'pmReleaseHubTab', title: 'PM Release Hub', icon: 'fa-rocket', domainSlug: 'delivery', domainLabel: 'Delivery & AI Learning', modulePath: './modules/pm_release_hub.js' },
        { path: '/app/pm/team', tabId: 'pmTeamWorkbenchTab', title: 'PM Team Management', icon: 'fa-users-gear', domainSlug: 'delivery', domainLabel: 'Delivery & AI Learning', requiredCapabilities: ['iam:manage_team'], modulePath: './modules/pm_team_workbench.js' },
        { path: '/app/workflows', tabId: 'workflowStudioTab', title: 'Workflow Studio', icon: 'fa-diagram-project', domainSlug: 'delivery', domainLabel: 'Delivery & AI Learning', requiredCapabilities: ['workflow:design', 'workflow:run'], denyPersonas: ['developer', 'dev_fe', 'dev_be', 'trainee', 'auditor', 'client'], allowEmptyCapsPersonas: ['pm', 'tech_lead', 'ba', 'qc'], modulePath: './modules/workflow_studio.js' },
        { path: '/app/learning', tabId: 'learningHubTab', title: 'AI Learning Hub', icon: 'fa-brain', domainSlug: 'delivery', domainLabel: 'Delivery & AI Learning', modulePath: './modules/learning_hub.js' },

        { path: '/app/graph/explorer', tabId: 'codeGraphTab', title: 'Graph Explorer', icon: 'fa-circle-nodes', domainSlug: 'graph', domainLabel: 'Code & Knowledge' },
        { path: '/app/graph/diff', tabId: 'compareTab', title: 'Branch Diff', icon: 'fa-code-compare', domainSlug: 'graph', domainLabel: 'Code & Knowledge' },
        { path: '/app/kb', tabId: 'kbTab', title: 'Unified KB & Trace', icon: 'fa-book-atlas', domainSlug: 'graph', domainLabel: 'Code & Knowledge' },

        { path: '/app/platform/plugins', tabId: 'pluginsTab', title: 'Plugins & Hardware', icon: 'fa-cubes', domainSlug: 'platform', domainLabel: 'Platform & QA', hiddenFromNav: true, redirectTo: '/app/overview' },
        { path: '/app/platform/qa', tabId: 'v3TestingTab', title: 'v3.0 QA Layer 1', icon: 'fa-vial-circle-check', domainSlug: 'platform', domainLabel: 'Platform & QA', hiddenFromNav: true, redirectTo: '/app/qa/workbench' },
        { path: '/app/qa/workbench', tabId: 'qcWorkbenchTab', title: 'QC Workbench', icon: 'fa-flask-vial', domainSlug: 'platform', domainLabel: 'Platform & QA', modulePath: './modules/qc_workbench.js' },
        { path: '/app/qa/compare', tabId: 'qcCompareTab', title: 'Test Case Compare', icon: 'fa-scale-balanced', domainSlug: 'platform', domainLabel: 'Platform & QA', modulePath: './modules/qc_compare.js' },
        { path: '/app/qa/uat', tabId: 'qcUatTab', title: 'UAT Cycles', icon: 'fa-clipboard-check', domainSlug: 'platform', domainLabel: 'Platform & QA', modulePath: './modules/qc_uat.js' },
        { path: '/app/qa/rca', tabId: 'qcRcaTab', title: 'RCA Triage', icon: 'fa-bug-slash', domainSlug: 'platform', domainLabel: 'Platform & QA', modulePath: './modules/qc_rca.js' },
        { path: '/app/translate', tabId: 'translationStudioTab', title: 'Translation Studio', icon: 'fa-language', domainSlug: 'platform', domainLabel: 'Platform & QA', modulePath: './modules/translator_studio.js' },
        { path: '/app/templates', tabId: 'templateHubTab', title: 'Template Hub', icon: 'fa-file-contract', domainSlug: 'platform', domainLabel: 'Platform & QA', modulePath: './modules/template_hub.js' },
        { path: '/app/platform/mcp', tabId: 'mcpTab', title: 'MCP Clients', icon: 'fa-network-wired', domainSlug: 'platform', domainLabel: 'Platform & QA', hiddenFromNav: true, redirectTo: '/app/onboarding' },

        { path: '/app/settings/ai', tabId: 'aiSettingsTab', title: 'AI & LLM Settings', icon: 'fa-wand-magic-sparkles', domainSlug: 'settings', domainLabel: 'Settings & IAM', hiddenFromNav: true, redirectTo: '/app/admin/gateway' },
        { path: '/app/settings/profile', tabId: 'profileTab', title: 'My Profile & Keys', icon: 'fa-id-badge', domainSlug: 'settings', domainLabel: 'Settings & IAM' },
        { path: '/app/settings/iam', tabId: 'authAdminTab', title: 'Identity & RBAC', icon: 'fa-user-shield', domainSlug: 'settings', domainLabel: 'Settings & IAM', adminOnly: true, hiddenFromNav: true, redirectTo: '/app/pm/team' },
        { path: '/app/admin/gateway', tabId: 'adminGatewayConsoleTab', title: 'Gateway Console', icon: 'fa-server', domainSlug: 'settings', domainLabel: 'Settings & IAM', adminOnly: true, modulePath: './modules/admin_gateway_console.js' },
        { path: '/app/admin/audit', tabId: 'auditConsoleTab', title: 'Security & Audit Console', icon: 'fa-file-shield', domainSlug: 'settings', domainLabel: 'Settings & IAM', requiredCapabilities: ['audit:read', 'audit:read_global', 'audit:read_project'], modulePath: './modules/audit_console.js' },

        { path: '/app/portal', tabId: 'clientPortalTab', title: 'Client Portal', icon: 'fa-building-user', domainSlug: 'portal', domainLabel: 'Client Portal', portalAllowed: true, modulePath: './modules/client_portal.js' }
    ];

    const ROUTE_ALIASES = {
        '/': '/app/overview',
        '/app': '/app/overview',
        '/app/workspace': '/app/overview',
        '/app/documents': '/app/docs',
        '/app/projects': '/app/workspace/projects',
        '/app/sources': '/app/workspace/sources',
        '/app/memories': '/app/workspace/memories',
        '/app/search': '/app/workspace/search',
        '/app/ba': '/app/ba/workspace',
        '/app/ba/requirements': '/app/ba/workspace',
        '/app/ba/specs': '/app/ba/spec-studio',
        '/app/pm': '/app/pm/release-hub',
        '/app/pm/release-gate': '/app/pm/release-hub',
        '/app/pm/release-notes': '/app/pm/release-hub',
        '/app/feedback': '/app/learning',
        '/app/graph': '/app/graph/explorer',
        '/app/diff': '/app/graph/diff',
        '/app/platform': '/app/platform/plugins',
        '/app/plugins': '/app/platform/plugins',
        '/app/qa': '/app/platform/qa',
        '/app/qa/diff-to-tests': '/app/qa/workbench',
        '/app/v3': '/app/platform/qa',
        '/app/mcp': '/app/platform/mcp',
        '/app/settings': '/app/settings/ai',
        '/app/ai': '/app/settings/ai',
        '/app/profile': '/app/settings/profile',
        '/app/iam': '/app/settings/iam',
        '/app/auth': '/app/settings/iam',
        '/app/client': '/app/portal'
    };

    const tabHooksMap = new Map();
    const loadedModuleCache = new Map();

    function registerTabHooksInternal(tabId, onActivateFn) {
        if (!tabId || typeof onActivateFn !== 'function') return () => {};
        if (!tabHooksMap.has(tabId)) {
            tabHooksMap.set(tabId, new Set());
        }
        const hookSet = tabHooksMap.get(tabId);
        hookSet.add(onActivateFn);
        return () => {
            hookSet.delete(onActivateFn);
        };
    }

    function registerRoutesInternal(routeDefs) {
        const list = Array.isArray(routeDefs) ? routeDefs : [routeDefs];
        list.forEach(def => {
            if (!def || typeof def !== 'object' || !def.path || !def.tabId) return;
            const cleanPath = String(def.path).trim().replace(/\/+$/, '') || '/app/overview';
            const domainSlug = def.domainSlug || 'workspace';
            const domainLabel = def.domainLabel || DOMAINS[domainSlug]?.label || 'Workspace';

            if (!DOMAINS[domainSlug]) {
                DOMAINS[domainSlug] = { slug: domainSlug, label: domainLabel, defaultPath: cleanPath };
                DOMAIN_DEFAULT_ROUTE[domainLabel] = cleanPath;
            }

            const existingIdx = ROUTES.findIndex(r => r.path === cleanPath);
            const normalizedDef = {
                path: cleanPath,
                tabId: def.tabId,
                title: def.title || def.tabId,
                icon: def.icon || 'fa-cube',
                domainSlug,
                domainLabel,
                adminOnly: Boolean(def.adminOnly),
                portalAllowed: Boolean(def.portalAllowed),
                requiredCapabilities: Array.isArray(def.requiredCapabilities) ? def.requiredCapabilities : [],
                denyPersonas: Array.isArray(def.denyPersonas) ? def.denyPersonas : [],
                allowEmptyCapsPersonas: Array.isArray(def.allowEmptyCapsPersonas) ? def.allowEmptyCapsPersonas : [],
                modulePath: def.modulePath || ''
            };
            if (existingIdx >= 0) {
                ROUTES[existingIdx] = { ...ROUTES[existingIdx], ...normalizedDef };
            } else {
                ROUTES.push(normalizedDef);
            }

            if (Array.isArray(def.aliases)) {
                def.aliases.forEach(alias => {
                    const cleanAlias = String(alias || '').trim().replace(/\/+$/, '');
                    if (cleanAlias && cleanAlias.startsWith('/')) {
                        ROUTE_ALIASES[cleanAlias] = cleanPath;
                    }
                });
            }

            if (typeof def.onActivate === 'function') {
                registerTabHooksInternal(def.tabId, def.onActivate);
            }
        });
    }

    async function activateModularTab(route, targetContent, queryContext) {
        const modPath = route?.modulePath || targetContent?.dataset?.module || '';
        let loadedMod = null;

        if (modPath) {
            if (loadedModuleCache.has(modPath)) {
                loadedMod = loadedModuleCache.get(modPath);
            } else {
                try {
                    const versionedModPath = modPath.includes('?')
                        ? `${modPath}&v=${PB_MODULE_VERSION}`
                        : `${modPath}?v=${PB_MODULE_VERSION}`;
                    loadedMod = await import(versionedModPath);
                    loadedModuleCache.set(modPath, loadedMod);
                    if (loadedMod && typeof loadedMod.init === 'function') {
                        await loadedMod.init({
                            workbench: PBWorkbench,
                            container: targetContent,
                            context: PBWorkbench.getContext(),
                            route
                        });
                    } else if (loadedMod && typeof loadedMod.default === 'function') {
                        await loadedMod.default({
                            workbench: PBWorkbench,
                            container: targetContent,
                            context: PBWorkbench.getContext(),
                            route
                        });
                    }
                } catch (_) {
                    // Optional Wave 2/3 module not yet present — fail silently without console errors
                    loadedModuleCache.set(modPath, null);
                    loadedMod = null;
                }
            }
        }

        const hookPayload = {
            route,
            tabEl: targetContent,
            container: targetContent,
            queryContext,
            context: PBWorkbench.getContext(),
            account: PBWorkbench.getAccount(),
            searchParams: new URLSearchParams(window.location.search)
        };

        const hooks = tabHooksMap.get(route.tabId);
        if (hooks && hooks.size > 0) {
            for (const fn of Array.from(hooks)) {
                try {
                    await fn(hookPayload);
                } catch (err) {
                    console.warn(`Tab hook error for ${route.tabId}:`, err);
                }
            }
        } else if (loadedMod && typeof loadedMod.onActivate === 'function') {
            try {
                await loadedMod.onActivate(hookPayload);
            } catch (err) {
                console.warn(`Module onActivate error for ${route.tabId}:`, err);
            }
        } else if (loadedMod && typeof loadedMod.activate === 'function') {
            try {
                await loadedMod.activate(targetContent, hookPayload);
            } catch (err) {
                console.warn(`Module activate error for ${route.tabId}:`, err);
            }
        } else if (loadedMod && typeof loadedMod.mount === 'function') {
            try {
                await loadedMod.mount(targetContent, hookPayload);
            } catch (err) {
                console.warn(`Module mount error for ${route.tabId}:`, err);
            }
        }
    }

    let activeRoutePath = '/app/overview';

    function normalizePathname(rawPathname) {
        let p = String(rawPathname || '/').trim() || '/';
        if (p.length > 1 && p.endsWith('/')) {
            p = p.replace(/\/+$/, '') || '/';
        }
        if (p === '/login' || p === '/register') return p;
        if (p === '/dashboard') return '/app/overview';
        if (p.startsWith('/dashboard/')) {
            p = '/app/' + p.slice('/dashboard/'.length);
        }
        if (ROUTE_ALIASES[p]) {
            p = ROUTE_ALIASES[p];
        }
        const matched = ROUTES.find(r => r.path === p);
        return matched ? matched.path : '/app/overview';
    }

    function getRouteByPath(pathname) {
        const norm = normalizePathname(pathname);
        return ROUTES.find(r => r.path === norm) || ROUTES[0];
    }

    function getRouteByTabId(tabId) {
        const resolvedId = tabId === 'authTab' ? 'authAdminTab' : tabId;
        return ROUTES.find(r => r.tabId === resolvedId) || ROUTES[0];
    }

    function isSafeInternalAppUrl(candidate) {
        if (!candidate || typeof candidate !== 'string') return false;
        if (!candidate.startsWith('/') || candidate.startsWith('//')) return false;
        try {
            const parsed = new URL(candidate, window.location.origin);
            if (parsed.origin !== window.location.origin) return false;
            const norm = normalizePathname(parsed.pathname);
            return norm.startsWith('/app/');
        } catch (_) {
            return false;
        }
    }

    // Seed workspace project/branch selection from initial URL query parameters if present
    (function seedStorageFromInitialUrl() {
        try {
            const initParams = new URLSearchParams(window.location.search);
            const urlProj = (initParams.get('project') || '').trim();
            const urlBranch = (initParams.get('branch') || '').trim();
            if (urlProj) {
                localStorage.setItem('activeProject', urlProj);
                if (initParams.has('source')) {
                    const rawSrc = (initParams.get('source') || '').trim();
                    localStorage.setItem(`source_${urlProj}`, rawSrc === '*' ? '' : rawSrc);
                }
                if (urlBranch) {
                    localStorage.setItem(`branch_${urlProj}`, urlBranch === 'all' ? '%' : urlBranch);
                }
            }
        } catch (_) {
            // Ignore malformed query string
        }
    })();

    // =========================================================================
    // 4. Accessible Popover Toasts, Screen Reader Announcer & Native Dialogs
    // =========================================================================
    function announceSr(message) {
        if (!srAnnouncer || !message) return;
        srAnnouncer.textContent = '';
        requestAnimationFrame(() => {
            srAnnouncer.textContent = message;
        });
    }

    function hasOpenModalDialog() {
        return Boolean(document.querySelector('dialog[open]'));
    }

    function repositionOpenToasts() {
        if (!toastRegion) return;
        const openToasts = Array.from(toastRegion.querySelectorAll('.toast-item'));
        const count = openToasts.length;
        openToasts.forEach((item, idx) => {
            const stackIndex = count - 1 - idx;
            item.style.setProperty('--toast-index', String(stackIndex));
        });
    }

    function showToast(message, type = 'info', durationMs = 4500) {
        const text = toDisplayText(message, '').trim();
        if (!text) return;
        announceSr(text);

        if (hasOpenModalDialog()) {
            pendingToasts.push({ message: text, type, durationMs });
            return;
        }

        if (!toastRegion) return;

        const normalizedType = type === 'error' ? 'danger' : type;
        const iconMap = {
            success: 'fa-circle-check',
            danger: 'fa-circle-exclamation',
            warning: 'fa-triangle-exclamation',
            info: 'fa-circle-info'
        };

        const toast = document.createElement('div');
        toast.setAttribute('popover', 'manual');
        toast.className = `toast-item toast-${normalizedType}`;

        const bodyWrap = document.createElement('div');
        bodyWrap.style.display = 'flex';
        bodyWrap.style.alignItems = 'center';
        bodyWrap.style.gap = '0.55rem';
        bodyWrap.style.minWidth = '0';

        const icon = document.createElement('i');
        icon.className = `fa-solid ${iconMap[normalizedType] || iconMap.info}`;
        icon.setAttribute('aria-hidden', 'true');

        const span = document.createElement('span');
        span.textContent = text;
        span.style.fontSize = '0.85rem';
        span.style.lineHeight = '1.4';
        span.style.wordBreak = 'break-word';

        bodyWrap.appendChild(icon);
        bodyWrap.appendChild(span);

        const closeBtn = document.createElement('button');
        closeBtn.type = 'button';
        closeBtn.className = 'btn-icon-only';
        closeBtn.setAttribute('aria-label', 'Dismiss notification');
        closeBtn.innerHTML = '<i class="fa-solid fa-xmark" aria-hidden="true"></i>';

        toast.appendChild(bodyWrap);
        toast.appendChild(closeBtn);
        toastRegion.appendChild(toast);
        repositionOpenToasts();

        if (typeof toast.showPopover === 'function') {
            try {
                toast.showPopover();
            } catch (_) {
                toast.classList.add(':popover-open');
                toast.style.display = 'flex';
            }
        } else {
            toast.classList.add(':popover-open');
            toast.style.display = 'flex';
        }

        let timerId = null;
        let dismissed = false;

        const dismiss = () => {
            if (dismissed) return;
            dismissed = true;
            if (timerId) clearTimeout(timerId);
            if (typeof toast.hidePopover === 'function') {
                try {
                    toast.hidePopover();
                } catch (_) {
                    // ignore
                }
            }
            toast.remove();
            repositionOpenToasts();
        };

        const startTimer = () => {
            if (durationMs <= 0) return;
            if (timerId) clearTimeout(timerId);
            timerId = setTimeout(dismiss, durationMs);
        };

        const pauseTimer = () => {
            if (timerId) {
                clearTimeout(timerId);
                timerId = null;
            }
        };

        closeBtn.addEventListener('click', dismiss);
        toast.addEventListener('focusin', pauseTimer);
        toast.addEventListener('mouseenter', pauseTimer);
        toast.addEventListener('focusout', startTimer);
        toast.addEventListener('mouseleave', startTimer);

        startTimer();
    }

    function flushPendingToasts() {
        if (hasOpenModalDialog() || pendingToasts.length === 0) return;
        const queued = pendingToasts.splice(0, pendingToasts.length);
        queued.forEach(item => showToast(item.message, item.type, item.durationMs));
    }

    document.querySelectorAll('dialog').forEach(dlg => {
        dlg.addEventListener('close', () => {
            setTimeout(flushPendingToasts, 50);
        });
    });

    function confirmAction({
        title = 'Confirm Action',
        message = 'Are you sure you want to proceed?',
        confirmLabel = 'Confirm',
        danger = true
    } = {}) {
        if (!confirmDialog) return Promise.resolve(false);

        return new Promise((resolve) => {
            confirmDialog.returnValue = '';
            if (confirmDialogTitle) confirmDialogTitle.textContent = title;
            if (confirmDialogMessage) confirmDialogMessage.textContent = message;
            if (confirmDialogSubmit) {
                confirmDialogSubmit.textContent = confirmLabel;
                confirmDialogSubmit.className = danger ? 'btn btn-danger' : 'btn btn-primary';
            }

            const onClose = () => {
                const confirmed = confirmDialog.returnValue === 'confirm';
                confirmDialog.returnValue = '';
                resolve(confirmed);
            };

            confirmDialog.addEventListener('close', onClose, { once: true });
            confirmDialog.showModal();

            const cancelBtn = confirmDialog.querySelector('button[value="cancel"]');
            if (cancelBtn) {
                requestAnimationFrame(() => cancelBtn.focus());
            }
        });
    }

    let secretRevealCopyTimer = null;
    let secretRevealCopyLabelDefault = 'Copy';

    function legacyCopySecretText(text) {
        const previousFocus = document.activeElement;
        const field = document.createElement('textarea');
        field.value = text;
        field.setAttribute('readonly', '');
        field.style.cssText = 'position:fixed;inset-block-start:0;opacity:0';
        const host = document.querySelector('dialog[open]') || document.body;
        host.append(field);
        field.select();
        try {
            return document.execCommand('copy');
        } catch (_) {
            return false;
        } finally {
            field.remove();
            if (previousFocus && typeof previousFocus.focus === 'function') {
                previousFocus.focus({ preventScroll: true });
            }
        }
    }

    function showSecretReveal({ title = 'Credential Created', subtitle, secret, copyLabel = 'Copy', doneLabel = 'Done' }) {
        if (!secretRevealDialog || !secretRevealValue) return;
        if (secretRevealTitle) secretRevealTitle.textContent = title;
        if (secretRevealSubtitle) {
            secretRevealSubtitle.textContent = subtitle
                || 'Copy this credential now. For your security, the full secret value will not be shown again.';
        }
        secretRevealCopyLabelDefault = String(copyLabel || 'Copy');
        if (btnCopySecretReveal) {
            if (secretRevealCopyTimer) {
                clearTimeout(secretRevealCopyTimer);
                secretRevealCopyTimer = null;
            }
            btnCopySecretReveal.innerHTML = `<i class="fa-solid fa-copy" aria-hidden="true"></i> ${escapeHTML(secretRevealCopyLabelDefault)}`;
        }
        const doneBtn = secretRevealDialog.querySelector('form.dialog-actions button[type="submit"]');
        if (doneBtn) doneBtn.textContent = String(doneLabel || 'Done');
        secretRevealValue.textContent = secret || '';
        secretRevealDialog.returnValue = '';
        secretRevealDialog.showModal();
    }

    if (btnCopySecretReveal) {
        btnCopySecretReveal.addEventListener('click', async () => {
            const val = secretRevealValue ? secretRevealValue.textContent : '';
            if (!val) return;
            const copy = getSeedTokenCopy();
            const okLabel = isEnglishLocale() ? 'Copied' : copy.copiedLabel;
            const ok = await copyTextToClipboard(val, secretRevealDialog);
            if (!ok) {
                showToast('Clipboard copy failed: unavailable or blocked', 'error');
                return;
            }
            if (secretRevealCopyTimer) clearTimeout(secretRevealCopyTimer);
            btnCopySecretReveal.innerHTML = `<i class="fa-solid fa-check" aria-hidden="true"></i> ${escapeHTML(okLabel)}`;
            secretRevealCopyTimer = setTimeout(() => {
                btnCopySecretReveal.innerHTML = `<i class="fa-solid fa-copy" aria-hidden="true"></i> ${escapeHTML(secretRevealCopyLabelDefault)}`;
                secretRevealCopyTimer = null;
            }, 1800);
            announceSr('Secret copied to clipboard');
        });
    }

    // =========================================================================
    // 5. Theme Toggle (modern-web-guidance: dark-mode-toggle)
    // =========================================================================
    const darkSchemeMedia = window.matchMedia('(prefers-color-scheme: dark)');
    const colorSchemeMeta = document.querySelector('meta[name="color-scheme"]');

    function getSystemScheme() {
        return darkSchemeMedia.matches ? 'dark' : 'light';
    }

    function getRenderedScheme() {
        const stored = localStorage.getItem('pb-color-scheme');
        if (stored === 'dark' || stored === 'light') return stored;
        const metaVal = colorSchemeMeta ? colorSchemeMeta.content.trim() : '';
        if (metaVal === 'dark' || metaVal === 'light') return metaVal;
        return getSystemScheme();
    }

    function syncThemeControls() {
        const activeScheme = getRenderedScheme();
        if (colorSchemeMeta) {
            const stored = localStorage.getItem('pb-color-scheme');
            colorSchemeMeta.content = (stored === 'dark' || stored === 'light') ? stored : 'light dark';
        }
        if (btnThemeToggle) {
            const nextLabel = activeScheme === 'dark' ? 'Switch to light theme' : 'Switch to dark theme';
            btnThemeToggle.setAttribute('aria-label', nextLabel);
            btnThemeToggle.setAttribute('aria-pressed', activeScheme === 'dark' ? 'true' : 'false');
        }
        const themeToggleIcon = document.getElementById('themeToggleIcon');
        if (themeToggleIcon) {
            themeToggleIcon.className = activeScheme === 'dark' ? 'fa-solid fa-sun' : 'fa-solid fa-moon';
        }
    }

    function toggleColorTheme() {
        const current = getRenderedScheme();
        const next = current === 'dark' ? 'light' : 'dark';
        const sys = getSystemScheme();

        if (next === sys) {
            localStorage.removeItem('pb-color-scheme');
        } else {
            localStorage.setItem('pb-color-scheme', next);
        }
        syncThemeControls();

        if (cgNetwork && cgNodesList.length > 0) {
            renderCodeGraph(cgNodesList, cgEdgesList);
        }
        showToast(`Theme switched to ${next} mode`, 'info', 2500);
    }

    if (btnThemeToggle) {
        btnThemeToggle.addEventListener('click', toggleColorTheme);
    }

    window.addEventListener('storage', (e) => {
        if (e.key === 'pb-color-scheme') {
            syncThemeControls();
            if (cgNetwork && cgNodesList.length > 0) {
                renderCodeGraph(cgNodesList, cgEdgesList);
            }
        }
    });

    if (typeof darkSchemeMedia.addEventListener === 'function') {
        darkSchemeMedia.addEventListener('change', () => {
            syncThemeControls();
            if (cgNetwork && cgNodesList.length > 0) {
                renderCodeGraph(cgNodesList, cgEdgesList);
            }
        });
    }

    syncThemeControls();

    // =========================================================================
    // 6. Form Validation ARIA Sync (validate-input-after-interaction)
    // =========================================================================
    function syncFieldValidationState(el, forceCheck = false) {
        if (!el || typeof el.checkValidity !== 'function') return true;
        if (!el.hasAttribute('data-base-describedby')) {
            el.setAttribute('data-base-describedby', el.getAttribute('aria-describedby') || '');
        }
        const baseDesc = el.getAttribute('data-base-describedby') || '';
        const errId = el.getAttribute('data-error');
        const isValid = el.validity.valid;

        if (!isValid && (forceCheck || el.dataset.interacted === 'true')) {
            el.classList.add('user-invalid-fallback');
            el.setAttribute('aria-invalid', 'true');
            if (errId) {
                const tokens = baseDesc.split(/\s+/).filter(Boolean);
                if (!tokens.includes(errId)) tokens.push(errId);
                el.setAttribute('aria-describedby', tokens.join(' '));
            }
        } else if (isValid) {
            el.classList.remove('user-invalid-fallback');
            el.setAttribute('aria-invalid', 'false');
            if (baseDesc) {
                el.setAttribute('aria-describedby', baseDesc);
            } else {
                el.removeAttribute('aria-describedby');
            }
        }
        return isValid;
    }

    function setupFormValidationAria() {
        const fields = document.querySelectorAll('input[data-error], input[required], select[required], textarea[required]');
        fields.forEach(el => {
            el.setAttribute('aria-invalid', 'false');
            if (!el.hasAttribute('data-base-describedby')) {
                el.setAttribute('data-base-describedby', el.getAttribute('aria-describedby') || '');
            }
            el.addEventListener('blur', () => {
                if (el.value !== '' || el.required) {
                    el.dataset.interacted = 'true';
                    syncFieldValidationState(el, true);
                }
            });
            el.addEventListener('input', () => {
                if (el.dataset.interacted === 'true' || el.classList.contains('user-invalid-fallback')) {
                    syncFieldValidationState(el, true);
                }
            });
            el.addEventListener('invalid', () => {
                el.dataset.interacted = 'true';
                syncFieldValidationState(el, true);
            });
        });
    }

    setupFormValidationAria();

    // =========================================================================
    // 7. New Project Dialog & Command Palette Dialog
    // =========================================================================
    function openNewProjectModal() {
        if (!newProjectDialog) return;
        if (!newProjectDialog.open) {
            newProjectDialog.returnValue = '';
            newProjectDialog.showModal();
        }
        if (dialogProjectId) {
            requestAnimationFrame(() => dialogProjectId.focus());
        }
    }

    if (btnAddProject) {
        btnAddProject.addEventListener('click', () => {
            // Ensure dialog opens even if Invoker Commands API is unsupported
            setTimeout(() => {
                if (newProjectDialog && !newProjectDialog.open) {
                    openNewProjectModal();
                }
            }, 0);
        });
    }

    if (newProjectDialog) {
        const closeBtn = newProjectDialog.querySelector('[command="close"][commandfor="newProjectDialog"]');
        if (closeBtn) {
            closeBtn.addEventListener('click', () => {
                if (newProjectDialog.open) newProjectDialog.close('cancel');
            });
        }
    }

    if (newProjectDialogForm) {
        newProjectDialogForm.addEventListener('submit', async (e) => {
            e.preventDefault();
            const id = (dialogProjectId?.value || '').trim();
            const name = (dialogProjectName?.value || '').trim();
            const description = (dialogProjectDesc?.value || '').trim();
            const shouldOpenCrossProjectImport = Boolean(document.getElementById('dialogOpenCrossProjectImport')?.checked);
            if (!id || !name) {
                showToast('Project ID and Display Name are required.', 'warning');
                return;
            }

            const submitBtn = newProjectDialogForm.querySelector('button[type="submit"]');
            if (submitBtn) submitBtn.disabled = true;

            try {
                const res = await fetch('/codegraph/projects', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        id,
                        name,
                        description: description || `Workspace ${name}`
                    })
                });
                if (!res.ok) {
                    throw new Error(await extractErrorMessage(res, 'Failed to register project.'));
                }
                newProjectDialogForm.reset();
                if (newProjectDialog.open) newProjectDialog.close('created');
                showToast(`Project '${id}' created successfully.`, 'success');

                await loadProjects();
                const baseId = id.includes(':') ? id.split(':')[0] : id;
                if (currentProjectSelect) {
                    if (Array.from(currentProjectSelect.options).some(o => o.value === baseId)) {
                        currentProjectSelect.value = baseId;
                        currentProjectSelect.dispatchEvent(new Event('change'));
                    }
                }
                const regTab = document.getElementById('projectRegistryTab');
                if (regTab && regTab.classList.contains('active')) {
                    loadProjectsList();
                }

                if (shouldOpenCrossProjectImport) {
                    navigateTo(`/app/docs?project=${encodeURIComponent(baseId)}`);
                    try {
                        const mod = await import('./modules/doc_hub.js');
                        const openImportFn = mod?.openCrossProjectImportModal
                            || mod?.default?.openCrossProjectImportModal
                            || window.PBDocHub?.openCrossProjectImportModal;
                        if (typeof openImportFn === 'function') {
                            openImportFn({ targetProjectId: baseId });
                        } else {
                            window.dispatchEvent(new CustomEvent('pb:open-cross-project-import', {
                                detail: { targetProjectId: baseId }
                            }));
                        }
                    } catch (_) {
                        window.dispatchEvent(new CustomEvent('pb:open-cross-project-import', {
                            detail: { targetProjectId: baseId }
                        }));
                    }
                }
            } catch (err) {
                if (newProjectDialog.open) newProjectDialog.close('error');
                showToast('Error creating project: ' + err.message, 'error');
            } finally {
                if (submitBtn) submitBtn.disabled = false;
            }
        });
    }

    function isReaderRole() {
        const effectiveRole = (currentAccount?.role || userRole || 'reader').toLowerCase();
        return effectiveRole === 'reader';
    }

    function getActiveProjectMembershipRole(projectId = '') {
        const effProj = String(projectId || getActiveProjectIdOrFallback() || '').trim();
        return getEffectiveProjectMembershipRole(currentAccount, effProj);
    }

    function isEffectiveProjectReader(projectId = '') {
        if (isReaderRole()) return true;
        const mrole = getActiveProjectMembershipRole(projectId);
        return mrole === 'kb_reader' || mrole === 'doc_reader';
    }

    function updateRegDbPreview() {
        if (!regDbNamePreview) return;
        const raw = (regProjectIdInput?.value || '').trim();
        if (!raw) {
            regDbNamePreview.textContent = 'DB: pb_proj_<slug>_<hash8> · Root Schema: pb_root';
            return;
        }
        regDbNamePreview.textContent = `DB: ${sanitizeProjectDbName(raw)} · Root Schema: pb_root`;
    }

    function updateBranchDialogSchemaPreview() {
        if (!branchDialogSchemaPreview) return;
        const projectId = (branchDialogProjectId?.value || '').trim();
        const projTopo = topologyProjectsMap[projectId];
        const rootBranch = projTopo?.root_branch || 'main';
        const rawBranch = (branchDialogName?.value || '').trim();
        if (!rawBranch) {
            branchDialogSchemaPreview.textContent = 'Schema: pb_br_<slug>_<hash8> (Graph + Docs & Memory)';
            return;
        }
        const schemaName = sanitizeBranchSchemaName(rawBranch, rootBranch);
        branchDialogSchemaPreview.textContent = `Schema: ${schemaName} (Graph + Docs & Memory)`;
    }

    function openNewBranchSchemaDialog(projectTopo) {
        if (!newBranchSchemaDialog || !projectTopo) return;
        const projectId = toDisplayText(projectTopo.project_id || projectTopo.id, '');
        const dbName = toDisplayText(projectTopo.db_name, sanitizeProjectDbName(projectId));
        const rootBranch = toDisplayText(projectTopo.root_branch, 'main');
        const branches = Array.isArray(projectTopo.branches) ? projectTopo.branches : [];

        if (branchDialogProjectId) branchDialogProjectId.value = projectId;
        if (newBranchSchemaProjectHint) {
            newBranchSchemaProjectHint.textContent = `Project: ${projectId} · DB: ${dbName}`;
        }
        if (branchDialogBase) {
            branchDialogBase.innerHTML = '';
            const branchNames = new Set([rootBranch]);
            branches.forEach(b => {
                const bn = toDisplayText(b?.branch_name, '').trim();
                if (bn) branchNames.add(bn);
            });
            Array.from(branchNames).forEach(bn => {
                const opt = document.createElement('option');
                opt.value = bn;
                opt.textContent = bn === rootBranch ? `${bn} (ROOT)` : bn;
                branchDialogBase.appendChild(opt);
            });
            branchDialogBase.value = rootBranch;
        }
        if (branchDialogName) branchDialogName.value = '';
        updateBranchDialogSchemaPreview();

        if (!newBranchSchemaDialog.open) {
            newBranchSchemaDialog.returnValue = '';
            newBranchSchemaDialog.showModal();
        }
        if (branchDialogName) {
            requestAnimationFrame(() => branchDialogName.focus());
        }
    }

    if (newBranchSchemaDialog) {
        const closeBranchBtn = newBranchSchemaDialog.querySelector('[command="close"][commandfor="newBranchSchemaDialog"]');
        if (closeBranchBtn) {
            closeBranchBtn.addEventListener('click', () => {
                if (newBranchSchemaDialog.open) newBranchSchemaDialog.close('cancel');
            });
        }
        if (btnCancelBranchDialog && btnCancelBranchDialog !== closeBranchBtn) {
            btnCancelBranchDialog.addEventListener('click', () => {
                if (newBranchSchemaDialog.open) newBranchSchemaDialog.close('cancel');
            });
        }
    }

    if (branchDialogName) {
        branchDialogName.addEventListener('input', updateBranchDialogSchemaPreview);
    }

    if (newBranchSchemaForm) {
        newBranchSchemaForm.addEventListener('submit', async (e) => {
            e.preventDefault();
            const projectId = (branchDialogProjectId?.value || '').trim();
            const branchName = (branchDialogName?.value || '').trim();
            const baseBranch = (branchDialogBase?.value || 'main').trim() || 'main';
            const author = (currentAccount?.username || currentUser?.value || '').trim();

            if (!projectId || !branchName) {
                showToast('Project ID and Branch Name are required.', 'warning');
                return;
            }

            if (btnSubmitBranchDialog) btnSubmitBranchDialog.disabled = true;
            try {
                const res = await fetch(`/master/projects/${encodeURIComponent(projectId)}/branches`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        branch_name: branchName,
                        base_branch: baseBranch,
                        author
                    })
                });
                if (!res.ok) {
                    throw new Error(await extractErrorMessage(res, 'Failed to provision branch schema.'));
                }
                newBranchSchemaForm.reset();
                if (newBranchSchemaDialog && newBranchSchemaDialog.open) {
                    newBranchSchemaDialog.close('created');
                }
                showToast(`Branch schema '${branchName}' provisioned in '${projectId}'.`, 'success');
                await loadProjects();
                await loadProjectsList();
            } catch (err) {
                showToast('Error provisioning branch schema: ' + err.message, 'error');
            } finally {
                if (btnSubmitBranchDialog) btnSubmitBranchDialog.disabled = false;
            }
        });
    }

    // Command Palette
    let paletteActiveIndex = 0;

    const ROUTE_VI_KEYWORDS = {
        '/app/overview': 'tổng quan trung tâm điều hành trang chủ bảng điều khiển dashboard home',
        '/app/onboarding': 'kết nối codevista hướng dẫn cài đặt onboarding mcp client kit',
        '/app/copilot': 'hỏi đáp ai trợ lý copilot chat tra cứu tri thức',
        '/app/docs': 'tài liệu kho tri thức document hub văn bản đặc tả tải lên upload',
        '/app/workspace/projects': 'dự án cơ sở dữ liệu project database kho dự án',
        '/app/workspace/sources': 'nguồn liên kết sub-source shared docs tài liệu dùng chung quan hệ',
        '/app/ba/workspace': 'không gian ba spec nghiệp vụ yêu cầu requirement',
        '/app/ba/rtm': 'ma trận rtm truy vết yêu cầu',
        '/app/ba/spec-studio': 'spec studio thiết kế đặc tả kỹ thuật',
        '/app/pm/release-hub': 'phát hành release hub tiến độ pm ghi chú phát hành',
        '/app/pm/team': 'đội ngũ phân quyền nhân sự thành viên team quản lý nhóm pm',
        '/app/workflows': 'quy trình tự động hóa workflow studio automation client web ae dag',
        '/app/learning': 'học tập ai learning hub phản hồi quy tắc rút kinh nghiệm',
        '/app/graph/explorer': 'mã nguồn codebase đồ thị codegraph graph explorer kiến trúc',
        '/app/graph/diff': 'so sánh nhánh branch diff thay đổi mã nguồn',
        '/app/kb': 'tri thức hợp nhất unified kb trace đồ thị kiến thức',
        '/app/qa/workbench': 'kiểm thử uat test case qc workbench',
        '/app/qa/uat': 'chu kỳ uat nghiệm thu',
        '/app/qa/rca': 'phân loại rca nguyên nhân lỗi bug triage',
        '/app/settings/profile': 'tài khoản hồ sơ cá nhân api key mật khẩu profile',
        '/app/admin/gateway': 'ai gateway vai trò role mcp codevista mô hình llm upstream phiên live',
        '/app/admin/audit': 'bảo mật kiểm toán audit dlp nhật ký an toàn',
        '/app/portal': 'cổng khách hàng client portal'
    };

    function normalizePaletteSearch(text) {
        return String(text || '')
            .toLowerCase()
            .replace(/đ/g, 'd')
            .normalize('NFD')
            .replace(/[\u0300-\u036f]/g, '')
            .trim();
    }

    function getCommandPaletteItems() {
        const portalOnly = PBWorkbench.isPortalOnly();
        const isEn = isEnglishLocale();
        const viewCommands = ROUTES
            .filter(route => !route.redirectTo && !route.hiddenFromNav && canAccessRoute(route))
            .map(route => {
                const navEl = (route.btnId ? document.getElementById(route.btnId) : null)
                    || document.querySelector(`.menu-link[data-tab="${route.tabId}"]`)
                    || document.querySelector(`.menu-link[data-route="${route.path}"]`);
                const liveLabel = navEl?.querySelector('.nav-label')?.textContent?.replace(/\s+/g, ' ').trim() || '';
                const viKeywords = ROUTE_VI_KEYWORDS[route.path] || '';
                const displayTitle = (!isEn && liveLabel) ? liveLabel : route.title;
                return {
                    id: `view:${route.tabId}`,
                    title: `${displayTitle} — ${route.path}`,
                    subtitle: route.domainLabel,
                    keywords: `${route.title} ${liveLabel} ${viKeywords} ${route.domainLabel} ${route.path} ${route.tabId}`.toLowerCase(),
                    icon: route.icon || 'fa-arrow-right',
                    run: () => navigateTo(buildContextualHref(route.path))
                };
            });

        if (portalOnly) {
            return viewCommands;
        }

        const actionCommands = [
            {
                id: 'action:sources-hub',
                title: isEn ? 'Manage Sub-Sources, Shared Docs & Cross-Source Relations' : 'Quản lý Nguồn phụ, Tài liệu dùng chung & Liên kết',
                subtitle: '/app/workspace/sources',
                keywords: 'sources relations shared docs bindings drift auto link cross source hub nguồn tài liệu liên kết',
                icon: 'fa-sitemap',
                run: () => navigateTo(buildContextualHref('/app/workspace/sources'))
            },
            {
                id: 'action:copy-route',
                title: isEn ? 'Copy Shareable Route URL' : 'Sao chép liên kết trang hiện tại',
                subtitle: 'Router',
                keywords: 'copy url route share link deep link sao chép liên kết đường dẫn',
                icon: 'fa-link',
                run: () => copyActiveRouteUrl()
            },
            {
                id: 'action:theme',
                title: isEn ? 'Toggle Color Theme (Light / Dark)' : 'Đổi giao diện Sáng / Tối',
                subtitle: 'Appearance',
                keywords: 'theme dark light mode toggle appearance giao diện sáng tối',
                icon: 'fa-circle-half-stroke',
                run: () => toggleColorTheme()
            },
            {
                id: 'action:refresh-hw',
                title: isEn ? 'Refresh Hardware & Local AI Telemetry' : 'Làm mới thông số Phần cứng & AI nội bộ',
                subtitle: 'Platform & QA',
                keywords: 'hardware gpu mps cuda ocr ollama refresh telemetry phần cứng làm mới',
                icon: 'fa-microchip',
                run: async () => {
                    await loadHardwareStatus();
                    showToast('Hardware telemetry refreshed.', 'success');
                }
            }
        ];

        if (userRole !== 'reader') {
            actionCommands.unshift({
                id: 'action:new-project',
                title: isEn ? 'Create New Project Space' : 'Tạo không gian Dự án mới',
                subtitle: 'Workspace Action',
                keywords: 'new project add create workspace tạo dự án mới',
                icon: 'fa-folder-plus',
                run: () => openNewProjectModal()
            });
        }

        return [...viewCommands, ...actionCommands];
    }

    function renderCommandPaletteResults(filterText = '') {
        if (!commandPaletteResults) return;
        const q = filterText.trim().toLowerCase();
        const normQ = normalizePaletteSearch(q);
        const items = getCommandPaletteItems().filter(item => {
            if (!q) return true;
            const hay = `${item.title} ${item.subtitle || ''} ${item.keywords || ''}`.toLowerCase();
            return hay.includes(q) || (normQ && normalizePaletteSearch(hay).includes(normQ));
        });

        commandPaletteResults.innerHTML = '';
        if (items.length === 0) {
            commandPaletteResults.innerHTML = '<div class="placeholder-item">No matching views or commands.</div>';
            paletteActiveIndex = 0;
            return;
        }

        if (paletteActiveIndex >= items.length) paletteActiveIndex = 0;

        items.forEach((item, idx) => {
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.className = 'menu-link';
            btn.setAttribute('role', 'option');
            btn.setAttribute('aria-selected', idx === paletteActiveIndex ? 'true' : 'false');
            if (idx === paletteActiveIndex) btn.classList.add('active');
            btn.innerHTML = `
                <i class="fa-solid ${item.icon}" aria-hidden="true"></i>
                <span class="nav-label">${escapeHTML(item.title)}</span>
                <span class="nav-badge">${escapeHTML(item.subtitle)}</span>
            `;
            btn.addEventListener('click', () => {
                if (commandPaletteDialog?.open) commandPaletteDialog.close();
                item.run();
            });
            commandPaletteResults.appendChild(btn);
        });
    }

    function openCommandPalette() {
        if (!commandPaletteDialog) return;
        if (!commandPaletteDialog.open) {
            commandPaletteDialog.showModal();
        }
        if (commandPaletteInput) {
            commandPaletteInput.value = '';
            paletteActiveIndex = 0;
            renderCommandPaletteResults('');
            requestAnimationFrame(() => commandPaletteInput.focus());
        }
    }

    if (btnOpenCommandPalette) {
        btnOpenCommandPalette.addEventListener('click', () => {
            setTimeout(() => {
                if (commandPaletteDialog && !commandPaletteDialog.open) {
                    openCommandPalette();
                } else if (commandPaletteDialog?.open) {
                    paletteActiveIndex = 0;
                    if (commandPaletteInput) commandPaletteInput.value = '';
                    renderCommandPaletteResults('');
                }
            }, 0);
        });
    }

    if (commandPaletteInput) {
        commandPaletteInput.addEventListener('input', () => {
            paletteActiveIndex = 0;
            renderCommandPaletteResults(commandPaletteInput.value);
        });

        commandPaletteInput.addEventListener('keydown', (e) => {
            const options = commandPaletteResults ? Array.from(commandPaletteResults.querySelectorAll('[role="option"]')) : [];
            if (options.length === 0) return;

            if (e.key === 'ArrowDown') {
                e.preventDefault();
                paletteActiveIndex = (paletteActiveIndex + 1) % options.length;
                renderCommandPaletteResults(commandPaletteInput.value);
            } else if (e.key === 'ArrowUp') {
                e.preventDefault();
                paletteActiveIndex = (paletteActiveIndex - 1 + options.length) % options.length;
                renderCommandPaletteResults(commandPaletteInput.value);
            } else if (e.key === 'Enter') {
                e.preventDefault();
                const selected = options[paletteActiveIndex];
                if (selected) selected.click();
            }
        });
    }

    if (commandPaletteDialog) {
        // Fallback outside-click light dismiss for browsers without closedby="any"
        commandPaletteDialog.addEventListener('click', (e) => {
            if (e.target === commandPaletteDialog && commandPaletteDialog.open) {
                commandPaletteDialog.close();
            }
        });
    }

    document.addEventListener('keydown', (e) => {
        if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
            if (loginScreen && loginScreen.style.display !== 'none') return;
            e.preventDefault();
            if (commandPaletteDialog?.open) {
                commandPaletteDialog.close();
            } else {
                openCommandPalette();
            }
            return;
        }

        if (e.key === 'Escape' && graphLayout?.classList.contains('is-fullscreen') && !hasOpenModalDialog()) {
            e.preventDefault();
            setGraphFullscreen(false);
            return;
        }

        if (!e.metaKey && !e.ctrlKey && !e.altKey && e.key.toLowerCase() === 'f') {
            const activeTag = document.activeElement?.tagName;
            const isEditable = activeTag === 'INPUT' || activeTag === 'TEXTAREA' || activeTag === 'SELECT' || document.activeElement?.isContentEditable;
            const cgTab = document.getElementById('codeGraphTab');
            if (!isEditable && !hasOpenModalDialog() && cgTab?.classList.contains('active')) {
                e.preventDefault();
                toggleGraphFullscreen();
            }
        }
    });

    // =========================================================================
    // 8. Enterprise Auth Gate & Session Lifecycle
    // =========================================================================
    const authModeTabs = [tabAuthPassword, tabAuthToken, tabAuthRegister].filter(Boolean);
    const authModePanes = {
        tabAuthPassword: authModePasswordPane,
        tabAuthToken: authModeTokenPane,
        tabAuthRegister: authModeRegisterPane
    };

    function setAppShellInert(isInert) {
        const flag = Boolean(isInert);
        const shellNodes = document.querySelectorAll('.topbar, .app-header, .sidebar, .dashboard-container, .app-footer');
        shellNodes.forEach((el) => {
            if (!el) return;
            el.inert = flag;
            if (flag) {
                el.setAttribute('inert', '');
                el.setAttribute('aria-hidden', 'true');
            } else {
                el.removeAttribute('inert');
                el.removeAttribute('aria-hidden');
            }
        });
        if (flag && document.activeElement && loginScreen && !loginScreen.contains(document.activeElement)) {
            if (typeof document.activeElement.blur === 'function') {
                document.activeElement.blur();
            }
        }
    }

    function getResetPasswordCopy() {
        if (isEnglishLocale()) {
            return {
                forgotPassword: 'Forgot password?',
                resetTitle: 'Reset Password',
                resetSubtitle: 'Enter the one-time recovery code issued by your Administrator or server.',
                resetIdentifierLabel: 'Username or Email',
                resetIdentifierPlaceholder: 'e.g. admin or name@company.com',
                resetCodeLabel: 'One-Time Recovery Code',
                resetNewPasswordLabel: 'New Password (min 8 characters)',
                resetNewPasswordPlaceholder: 'Enter new password',
                resetConfirmPasswordLabel: 'Confirm New Password',
                resetConfirmPasswordPlaceholder: 'Re-enter new password',
                resetSubmit: 'Reset Password',
                resetSubmitting: 'Resetting password...',
                resetBack: '← Back to sign in',
                resetHelpSummary: 'How to obtain a recovery code in an air-gapped ODC',
                resetHelpMemberLabel: 'Team members:',
                resetHelpMemberBody: ' contact your Admin or PM to receive a one-time recovery code.',
                resetHelpAdminLabel: 'Server Admin:',
                resetHelpAdminBody: ' run the following command on the ODC server:',
                errIdentifierRequired: 'Please enter your username or email.',
                errCodeRequired: 'Please enter your one-time recovery code.',
                errPasswordMin: 'New password must be at least 8 characters long.',
                errPasswordMismatch: 'Password confirmation does not match.',
                errResetFailed: 'Invalid account or recovery code. Please check and try again.',
                errResetForbidden: 'Password reset is not permitted for this account.',
                errResetRateLimited: 'Too many password reset attempts.',
                retryAfterSuffix: (sec) => ` Please try again in ${sec}s.`,
                resetSuccess: 'Password reset successful. Please sign in with your new password.'
            };
        }
        return {
            forgotPassword: 'Quên mật khẩu?',
            resetTitle: 'Đặt lại mật khẩu',
            resetSubtitle: 'Nhập mã khôi phục một lần do Quản trị viên hoặc máy chủ cấp.',
            resetIdentifierLabel: 'Tên đăng nhập hoặc Email',
            resetIdentifierPlaceholder: 'vd: admin hoặc ten@congty.com',
            resetCodeLabel: 'Mã khôi phục một lần',
            resetNewPasswordLabel: 'Mật khẩu mới (tối thiểu 8 ký tự)',
            resetNewPasswordPlaceholder: 'Nhập mật khẩu mới',
            resetConfirmPasswordLabel: 'Xác nhận mật khẩu mới',
            resetConfirmPasswordPlaceholder: 'Nhập lại mật khẩu mới',
            resetSubmit: 'Đặt lại mật khẩu',
            resetSubmitting: 'Đang đặt lại mật khẩu...',
            resetBack: '← Quay lại đăng nhập',
            resetHelpSummary: 'Cách lấy mã khôi phục trong môi trường ODC nội bộ',
            resetHelpMemberLabel: 'Thành viên:',
            resetHelpMemberBody: ' liên hệ Quản trị viên (Admin) hoặc PM để được cấp mã khôi phục một lần.',
            resetHelpAdminLabel: 'Admin máy chủ:',
            resetHelpAdminBody: ' chạy lệnh sau trên máy chủ ODC:',
            errIdentifierRequired: 'Vui lòng nhập tên đăng nhập hoặc email.',
            errCodeRequired: 'Vui lòng nhập mã khôi phục một lần.',
            errPasswordMin: 'Mật khẩu mới phải có tối thiểu 8 ký tự.',
            errPasswordMismatch: 'Xác nhận mật khẩu mới không khớp.',
            errResetFailed: 'Tài khoản hoặc mã khôi phục không hợp lệ. Vui lòng kiểm tra và thử lại.',
            errResetForbidden: 'Tài khoản này không được phép đặt lại mật khẩu.',
            errResetRateLimited: 'Bạn đã thử đặt lại mật khẩu quá nhiều lần.',
            retryAfterSuffix: (sec) => ` Vui lòng thử lại sau ${sec} giây.`,
            resetSuccess: 'Đặt lại mật khẩu thành công. Vui lòng đăng nhập bằng mật khẩu mới.'
        };
    }

    function applyLoginRecoveryLocale() {
        if (!loginScreen) return;
        const copy = getResetPasswordCopy();
        const textMap = {
            'auth.forgotPassword': copy.forgotPassword,
            'auth.resetTitle': copy.resetTitle,
            'auth.resetSubtitle': copy.resetSubtitle,
            'auth.resetIdentifierLabel': copy.resetIdentifierLabel,
            'auth.resetCodeLabel': copy.resetCodeLabel,
            'auth.resetNewPasswordLabel': copy.resetNewPasswordLabel,
            'auth.resetConfirmPasswordLabel': copy.resetConfirmPasswordLabel,
            'auth.resetSubmit': copy.resetSubmit,
            'auth.resetBack': copy.resetBack,
            'auth.resetHelpSummary': copy.resetHelpSummary
        };
        Object.entries(textMap).forEach(([key, val]) => {
            const el = loginScreen.querySelector(`[data-i18n="${key}"]`);
            if (el) el.textContent = val;
        });
        if (loginResetIdentifier) loginResetIdentifier.placeholder = copy.resetIdentifierPlaceholder;
        if (loginResetNewPassword) loginResetNewPassword.placeholder = copy.resetNewPasswordPlaceholder;
        if (loginResetConfirmPassword) loginResetConfirmPassword.placeholder = copy.resetConfirmPasswordPlaceholder;

        const memberHelpEl = loginScreen.querySelector('[data-i18n="auth.resetHelpMember"]');
        if (memberHelpEl) {
            memberHelpEl.textContent = '';
            const strong = document.createElement('strong');
            strong.textContent = copy.resetHelpMemberLabel;
            memberHelpEl.appendChild(strong);
            memberHelpEl.appendChild(document.createTextNode(copy.resetHelpMemberBody));
        }
        const adminHelpEl = loginScreen.querySelector('[data-i18n="auth.resetHelpAdmin"]');
        if (adminHelpEl) {
            adminHelpEl.textContent = '';
            const strong = document.createElement('strong');
            strong.textContent = copy.resetHelpAdminLabel;
            adminHelpEl.appendChild(strong);
            adminHelpEl.appendChild(document.createTextNode(copy.resetHelpAdminBody));
            const codeEl = document.createElement('code');
            codeEl.className = 'login-recovery-cli';
            codeEl.textContent = 'projectbrain reset-password --username admin --generate-recovery-code --env-file .env.ges';
            adminHelpEl.appendChild(codeEl);
        }
    }

    function clearLoginError() {
        if (loginError) {
            loginError.hidden = true;
            loginError.style.display = 'none';
        }
        if (loginErrorMsg) loginErrorMsg.textContent = '';
    }

    function clearLoginSuccess() {
        if (loginSuccess) {
            loginSuccess.hidden = true;
            loginSuccess.style.display = 'none';
        }
        if (loginSuccessMsg) loginSuccessMsg.textContent = '';
    }

    function clearLoginFeedback() {
        clearLoginError();
        clearLoginSuccess();
    }

    function showLoginError(msg) {
        clearLoginSuccess();
        if (loginErrorMsg) loginErrorMsg.textContent = msg;
        if (loginError) {
            loginError.hidden = false;
            loginError.style.display = 'flex';
        }
    }

    function showLoginSuccess(msg) {
        clearLoginError();
        if (loginSuccessMsg) loginSuccessMsg.textContent = msg;
        if (loginSuccess) {
            loginSuccess.hidden = false;
            loginSuccess.style.display = 'flex';
        }
    }

    function openResetPasswordPanel() {
        clearLoginFeedback();
        if (loginHeader) loginHeader.hidden = true;
        if (authModeTabsContainer) authModeTabsContainer.hidden = true;
        Object.values(authModePanes).forEach((pane) => {
            if (pane) pane.hidden = true;
        });
        if (loginResetPanel) loginResetPanel.hidden = false;

        const typedIdentifier = (loginIdentifier?.value || '').trim();
        if (loginResetIdentifier && typedIdentifier) {
            loginResetIdentifier.value = typedIdentifier;
        }
        document.title = `${getResetPasswordCopy().resetTitle} — ProjectBrain`;
        requestAnimationFrame(() => {
            if (loginResetIdentifier && !loginResetIdentifier.value.trim()) {
                loginResetIdentifier.focus();
            } else if (loginResetCode) {
                loginResetCode.focus();
            }
        });
    }

    function closeResetPasswordPanel({ focusIdentifier = false } = {}) {
        if (loginResetPanel) loginResetPanel.hidden = true;
        if (loginHeader) loginHeader.hidden = false;
        if (authModeTabsContainer) authModeTabsContainer.hidden = false;
        switchAuthMode(tabAuthPassword, { updateHistory: false });
        if (focusIdentifier && loginIdentifier) {
            requestAnimationFrame(() => loginIdentifier.focus());
        }
    }

    function getPendingNextFromUrl() {
        const params = new URLSearchParams(window.location.search);
        const rawNext = params.get('next') || pendingNextUrl || '';
        if (isSafeInternalAppUrl(rawNext)) {
            const parsed = new URL(rawNext, window.location.origin);
            return normalizePathname(parsed.pathname) + parsed.search;
        }
        return '';
    }

    function buildAuthUrl(tabEl, nextOverride = undefined) {
        const nextTarget = nextOverride !== undefined ? nextOverride : getPendingNextFromUrl();
        const params = new URLSearchParams();
        let authPath = '/login';
        if (tabEl === tabAuthRegister && allowRegistrationConfig) {
            authPath = '/register';
        } else if (tabEl === tabAuthToken) {
            params.set('mode', 'token');
        }
        if (nextTarget && nextTarget !== '/app/overview') {
            params.set('next', nextTarget);
        }
        const qs = params.toString();
        return qs ? `${authPath}?${qs}` : authPath;
    }

    function switchAuthMode(tabEl, { updateHistory = false, replaceHistory = false } = {}) {
        if (!tabEl || tabEl.hidden) return;
        if (loginResetPanel) loginResetPanel.hidden = true;
        if (loginHeader) loginHeader.hidden = false;
        if (authModeTabsContainer) authModeTabsContainer.hidden = false;
        clearLoginFeedback();
        authModeTabs.forEach(t => {
            const isSelected = t === tabEl;
            t.setAttribute('aria-selected', isSelected ? 'true' : 'false');
            t.setAttribute('tabindex', isSelected ? '0' : '-1');
            const pane = authModePanes[t.id];
            if (pane) pane.hidden = !isSelected;
        });

        const isReg = tabEl === tabAuthRegister;
        document.title = isReg
            ? 'Create Account — ProjectBrain v3.2'
            : 'Sign In — ProjectBrain v3.2';

        if (updateHistory || replaceHistory) {
            const targetUrl = buildAuthUrl(tabEl);
            const currentFull = window.location.pathname + window.location.search;
            if (targetUrl !== currentFull) {
                if (replaceHistory) {
                    window.history.replaceState({ auth: true }, '', targetUrl);
                } else {
                    window.history.pushState({ auth: true }, '', targetUrl);
                }
            }
        }
    }

    function syncAuthScreenFromUrl({ replaceNormalized = true } = {}) {
        const normPath = normalizePathname(window.location.pathname);
        const params = new URLSearchParams(window.location.search);
        if (normPath === '/register') {
            if (allowRegistrationConfig && tabAuthRegister && !tabAuthRegister.hidden) {
                switchAuthMode(tabAuthRegister, { replaceHistory: replaceNormalized });
            } else {
                switchAuthMode(tabAuthPassword, { replaceHistory: true });
            }
            return;
        }
        const mode = (params.get('mode') || '').toLowerCase();
        if (mode === 'token' && tabAuthToken) {
            switchAuthMode(tabAuthToken, { replaceHistory: replaceNormalized });
        } else {
            switchAuthMode(tabAuthPassword, { replaceHistory: replaceNormalized });
        }
    }

    authModeTabs.forEach(tab => {
        tab.addEventListener('click', () => switchAuthMode(tab, { updateHistory: true }));
        tab.addEventListener('keydown', (e) => {
            const visibleTabs = authModeTabs.filter(t => !t.hidden);
            const idx = visibleTabs.indexOf(tab);
            if (idx === -1) return;
            let nextIdx = idx;
            if (e.key === 'ArrowRight') nextIdx = (idx + 1) % visibleTabs.length;
            else if (e.key === 'ArrowLeft') nextIdx = (idx - 1 + visibleTabs.length) % visibleTabs.length;
            else if (e.key === 'Home') nextIdx = 0;
            else if (e.key === 'End') nextIdx = visibleTabs.length - 1;
            else return;
            e.preventDefault();
            visibleTabs[nextIdx].focus();
            switchAuthMode(visibleTabs[nextIdx], { updateHistory: true });
        });
    });

    function wirePasswordToggle(btnId, inputId) {
        const btn = document.getElementById(btnId);
        const input = document.getElementById(inputId);
        if (!btn || !input) return;
        btn.addEventListener('click', () => {
            const isHidden = input.type === 'password';
            input.type = isHidden ? 'text' : 'password';
            btn.setAttribute('aria-pressed', isHidden ? 'true' : 'false');
            const baseLabel = btn.getAttribute('aria-label') || 'password';
            if (/^(Hiện|Ẩn)\b/i.test(baseLabel)) {
                btn.setAttribute('aria-label', isHidden ? baseLabel.replace(/^Hiện/i, 'Ẩn') : baseLabel.replace(/^Ẩn/i, 'Hiện'));
            } else {
                btn.setAttribute('aria-label', isHidden ? baseLabel.replace(/^Show/i, 'Hide') : baseLabel.replace(/^Hide/i, 'Show'));
            }
            const icon = btn.querySelector('i');
            if (icon) {
                icon.className = isHidden ? 'fa-regular fa-eye-slash' : 'fa-regular fa-eye';
            }
        });
    }

    wirePasswordToggle('btnToggleLoginPassword', 'loginPassword');
    wirePasswordToggle('btnToggleTokenInput', 'loginToken');
    wirePasswordToggle('btnToggleRegPassword', 'regPassword');
    wirePasswordToggle('loginResetTogglePw', 'loginResetNewPassword');
    wirePasswordToggle('btnToggleCurrentPassword', 'currentPasswordInput');
    wirePasswordToggle('btnToggleNewPassword', 'newPasswordInput');
    wirePasswordToggle('btnToggleAiGeminiKey', 'aiGeminiKey');
    wirePasswordToggle('btnToggleAiOpenaiKey', 'aiOpenaiKey');
    wirePasswordToggle('btnToggleAiLocalAiKey', 'aiLocalAiKey');
    wirePasswordToggle('btnToggleAiPageGeminiKey', 'aiPageGeminiKey');
    wirePasswordToggle('btnToggleAiPageOpenaiKey', 'aiPageOpenaiKey');
    wirePasswordToggle('btnToggleAiPageLocalAiKey', 'aiPageLocalAiKey');

    if (loginForgotPasswordBtn) {
        loginForgotPasswordBtn.addEventListener('click', () => {
            openResetPasswordPanel();
        });
    }

    if (loginResetBackBtn) {
        loginResetBackBtn.addEventListener('click', () => {
            closeResetPasswordPanel({ focusIdentifier: true });
        });
    }

    applyLoginRecoveryLocale();
    if (loginScreen && window.getComputedStyle(loginScreen).display !== 'none') {
        setAppShellInert(true);
    }

    async function loadAuthConfig() {
        try {
            const res = await fetch('/auth/config');
            if (!res.ok) return;
            const cfg = await res.json();
            allowRegistrationConfig = Boolean(cfg.allow_registration);
            if (tabAuthRegister) {
                tabAuthRegister.hidden = !allowRegistrationConfig;
                if (!allowRegistrationConfig && tabAuthRegister.getAttribute('aria-selected') === 'true') {
                    switchAuthMode(tabAuthPassword, { replaceHistory: loginScreen?.style.display !== 'none' });
                }
            }
        } catch (err) {
            console.warn('Could not load /auth/config:', err);
        }
    }

    async function checkAuth() {
        await loadAuthConfig();
        const initialNormPath = normalizePathname(window.location.pathname);
        if (initialNormPath === '/login' || initialNormPath === '/register') {
            pendingNextUrl = getPendingNextFromUrl();
            showLoginGate({ preserveAuthUrl: true });
            return;
        }

        try {
            const res = await fetch('/auth/verify');
            if (res.ok) {
                const data = await res.json();
                await handleSuccessfulLogin(data, getStoredToken(), { fromInitialVerify: true });
            } else {
                setStoredToken('');
                showLoginGate();
            }
        } catch (err) {
            console.error('Error during session verification:', err);
            showLoginGate();
        }
    }

    function showLoginGate({ preserveAuthUrl = false, pushHistory = false } = {}) {
        stopTopbarGatewayHealthPolling();
        lastGatewayHealthData = null;
        clearLoginFeedback();
        if (loginResetPanel) loginResetPanel.hidden = true;
        if (loginHeader) loginHeader.hidden = false;
        if (authModeTabsContainer) authModeTabsContainer.hidden = false;
        if (dashboardContainer) dashboardContainer.style.display = 'none';
        if (loginScreen) loginScreen.style.display = 'flex';
        setAppShellInert(true);
        if (userProfileWidget) userProfileWidget.style.display = 'none';
        if (securitySeedBanner) securitySeedBanner.hidden = true;
        updateGesSeedTokenBanner(null);
        applyLoginRecoveryLocale();

        const normPath = normalizePathname(window.location.pathname);
        if (!preserveAuthUrl && normPath.startsWith('/app/')) {
            const requestedAppTarget = normPath + window.location.search;
            pendingNextUrl = requestedAppTarget !== '/app/overview' ? requestedAppTarget : '';
            const targetAuthUrl = buildAuthUrl(tabAuthPassword, pendingNextUrl);
            if (pushHistory) {
                window.history.pushState({ auth: true }, '', targetAuthUrl);
            } else {
                window.history.replaceState({ auth: true }, '', targetAuthUrl);
            }
            switchAuthMode(tabAuthPassword);
        } else {
            syncAuthScreenFromUrl({ replaceNormalized: !pushHistory });
        }
    }

    function computeInitials(account) {
        const src = (account?.display_name || account?.username || 'PB').trim();
        const parts = src.split(/[\s._-]+/).filter(Boolean);
        if (parts.length >= 2) {
            return (parts[0][0] + parts[1][0]).toUpperCase();
        }
        return src.slice(0, 2).toUpperCase();
    }

    const DEFAULT_SEED_TOKEN = 'pb_admin_default_token';
    const GES_SEED_TOKEN_BANNER_ID = 'gesSeedTokenBanner';
    const GES_SEED_TOKEN_BANNER_STYLE_ID = 'ges-seed-token-banner-styles';
    let rotateSeedInFlight = null;

    function isEnglishLocale() {
        try {
            return String(getLocale() || 'vi').toLowerCase().startsWith('en');
        } catch (_) {
            return false;
        }
    }

    function getSeedTokenCopy() {
        if (isEnglishLocale()) {
            return {
                title: 'Admin account is using the Day-0 default seed token',
                body: 'ODC security mode temporarily locks AI Gateway, 10 Roles & MCP, and Team Management until you rotate to a new secure token.',
                cta: 'Rotate Admin Token & Unlock Now',
                busy: 'Rotating token...',
                dialogTitle: 'Admin Token Rotated & ODC Unlocked',
                dialogSubtitle: 'Admin token rotated and AI Gateway, 10 Roles & MCP, and Team Management are now unlocked. Save this new token if you use MCP/CLI.',
                copyLabel: 'Copy New Token',
                doneLabel: 'Done',
                copiedLabel: 'Copied',
                successToast: 'Admin token rotated and ODC modules unlocked.',
                rotateFailed: 'Failed to rotate the default admin token.'
            };
        }
        return {
            title: 'Tài khoản Admin đang dùng token mặc định khởi tạo (Day-0)',
            body: 'Chế độ bảo mật ODC đang tạm khóa AI Gateway, 10 Vai trò & MCP và Quản lý Đội ngũ cho đến khi xoay sang token bảo mật mới.',
            cta: 'Xoay Token Admin & Mở khóa ngay',
            busy: 'Đang xoay token...',
            dialogTitle: 'Đã xoay Token Admin & Mở khóa ODC',
            dialogSubtitle: 'Đã xoay Token Admin và mở khóa toàn bộ AI Gateway, 10 Vai trò MCP và Quản lý Đội ngũ. Lưu token mới này nếu bạn dùng MCP/CLI.',
            copyLabel: 'Sao chép Token mới',
            doneLabel: 'Đóng',
            copiedLabel: 'Đã sao chép',
            successToast: 'Đã xoay Token Admin và mở khóa các module quản trị ODC.',
            rotateFailed: 'Không thể xoay token Admin mặc định.'
        };
    }

    function ensureGesSeedTokenBannerStyles() {
        if (document.getElementById(GES_SEED_TOKEN_BANNER_STYLE_ID)) return;
        const style = document.createElement('style');
        style.id = GES_SEED_TOKEN_BANNER_STYLE_ID;
        style.textContent = `
            .ges-seed-token-banner {
                display: flex;
                align-items: center;
                justify-content: space-between;
                gap: 0.9rem;
                flex-wrap: wrap;
                margin: 0 0 0.9rem 0;
                padding: 0.85rem 1rem;
                border-radius: var(--radius-md, 10px);
                border: 1px solid color-mix(in oklab, var(--amber, #d97706) 55%, var(--border-subtle, #cbd5e1));
                background: color-mix(in oklab, var(--amber-tint, #fef3c7) 85%, var(--bg-surface, #ffffff));
                color: var(--text-primary, #0f172a);
                box-shadow: 0 2px 10px rgba(15, 23, 42, 0.06);
            }
            .ges-seed-token-banner[hidden] {
                display: none !important;
            }
            .ges-seed-token-banner-body {
                display: flex;
                align-items: flex-start;
                gap: 0.7rem;
                flex: 1 1 320px;
                min-width: 0;
            }
            .ges-seed-token-banner-icon {
                color: var(--amber, #d97706);
                font-size: 1.15rem;
                margin-top: 0.1rem;
                flex-shrink: 0;
            }
            .ges-seed-token-banner-text {
                display: flex;
                flex-direction: column;
                gap: 0.2rem;
                min-width: 0;
            }
            .ges-seed-token-banner-title {
                margin: 0;
                font-size: 0.9rem;
                font-weight: 700;
                line-height: 1.3;
                color: var(--text-primary, #0f172a);
            }
            .ges-seed-token-banner-desc {
                margin: 0;
                font-size: 0.81rem;
                line-height: 1.4;
                color: var(--text-muted, #475569);
            }
            .ges-seed-token-banner-cta {
                flex-shrink: 0;
                white-space: nowrap;
                display: inline-flex;
                align-items: center;
                gap: 0.45rem;
                font-weight: 600;
            }
            .ges-seed-token-banner-cta:disabled {
                opacity: 0.7;
                cursor: wait;
            }
            @media (max-width: 720px) {
                .ges-seed-token-banner-cta {
                    width: 100%;
                    justify-content: center;
                }
            }
        `;
        document.head.appendChild(style);
    }

    function ensureGesSeedTokenBanner() {
        let banner = document.getElementById(GES_SEED_TOKEN_BANNER_ID);
        if (banner) return banner;
        const mainContent = document.getElementById('mainContent') || document.querySelector('.main-content');
        if (!mainContent) return null;
        ensureGesSeedTokenBannerStyles();
        banner = document.createElement('div');
        banner.id = GES_SEED_TOKEN_BANNER_ID;
        banner.className = 'ges-seed-token-banner';
        banner.setAttribute('role', 'status');
        banner.hidden = true;

        const body = document.createElement('div');
        body.className = 'ges-seed-token-banner-body';

        const icon = document.createElement('i');
        icon.className = 'fa-solid fa-shield-halved ges-seed-token-banner-icon';
        icon.setAttribute('aria-hidden', 'true');

        const textWrap = document.createElement('div');
        textWrap.className = 'ges-seed-token-banner-text';

        const titleEl = document.createElement('strong');
        titleEl.id = 'gesSeedTokenBannerTitle';
        titleEl.className = 'ges-seed-token-banner-title';

        const descEl = document.createElement('p');
        descEl.id = 'gesSeedTokenBannerBody';
        descEl.className = 'ges-seed-token-banner-desc';

        textWrap.appendChild(titleEl);
        textWrap.appendChild(descEl);
        body.appendChild(icon);
        body.appendChild(textWrap);

        const ctaBtn = document.createElement('button');
        ctaBtn.type = 'button';
        ctaBtn.id = 'btnGesRotateSeedToken';
        ctaBtn.className = 'btn btn-primary btn-sm ges-seed-token-banner-cta';
        ctaBtn.addEventListener('click', () => {
            rotateDefaultAdminToken();
        });

        banner.appendChild(body);
        banner.appendChild(ctaBtn);
        mainContent.prepend(banner);
        return banner;
    }

    function setRotateBannerBusy(isBusy) {
        const btn = document.getElementById('btnGesRotateSeedToken');
        if (!btn) return;
        const copy = getSeedTokenCopy();
        btn.disabled = Boolean(isBusy);
        btn.innerHTML = isBusy
            ? `<i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> ${escapeHTML(copy.busy)}`
            : `<i class="fa-solid fa-rotate" aria-hidden="true"></i> ${escapeHTML(copy.cta)}`;
    }

    function updateGesSeedTokenBanner(account) {
        const shouldShow = Boolean(
            account &&
            String(account.role || '').trim().toLowerCase() === 'admin' &&
            account.has_default_token === true
        );
        const existing = document.getElementById(GES_SEED_TOKEN_BANNER_ID);
        if (!shouldShow) {
            if (existing) existing.hidden = true;
            return;
        }
        const banner = existing || ensureGesSeedTokenBanner();
        if (!banner) return;
        const copy = getSeedTokenCopy();
        const titleEl = document.getElementById('gesSeedTokenBannerTitle');
        const descEl = document.getElementById('gesSeedTokenBannerBody');
        if (titleEl) titleEl.textContent = copy.title;
        if (descEl) descEl.textContent = copy.body;
        setRotateBannerBusy(Boolean(rotateSeedInFlight));
        banner.hidden = false;
    }

    function isLegacyAccountTokenSession(account) {
        const authMethod = String(account?.auth_method || '').trim().toLowerCase();
        const currentStored = getStoredToken();
        return authMethod === 'account_token'
            || authMethod === 'token'
            || Boolean(currentStored && currentStored === DEFAULT_SEED_TOKEN);
    }

    async function rotateDefaultAdminToken() {
        if (rotateSeedInFlight) return rotateSeedInFlight;
        const copy = getSeedTokenCopy();
        const account = currentAccount || PBWorkbench.getAccount();
        const username = String(account?.username || '').trim();
        if (!username) {
            showToast(copy.rotateFailed, 'error');
            return null;
        }

        const task = (async () => {
            setRotateBannerBusy(true);
            try {
                const res = await PBWorkbench.apiFetch(
                    `/auth/accounts/${encodeURIComponent(username)}/rotate-token`,
                    { method: 'POST' }
                );
                if (!res.ok) {
                    const msg = await PBWorkbench.extractApiError(res, copy.rotateFailed);
                    showToast(msg, 'error');
                    return null;
                }
                const data = await res.json();
                const newTok = String(data?.token || '').trim();
                if (!newTok) {
                    showToast(copy.rotateFailed, 'error');
                    return null;
                }

                // Preserve active legacy account-token auth in memory only (app.js never persists bearer tokens to localStorage/sessionStorage).
                if (isLegacyAccountTokenSession(account)) {
                    setStoredToken(newTok, { cookieSessionActive: false });
                }

                if (currentAccount && currentAccount.username === username) {
                    currentAccount.has_default_token = false;
                    updateSeedSecurityBanner(currentAccount);
                }

                await refreshCurrentAccount();

                showSecretReveal({
                    title: copy.dialogTitle,
                    subtitle: copy.dialogSubtitle,
                    secret: newTok,
                    copyLabel: copy.copyLabel,
                    doneLabel: copy.doneLabel
                });

                showToast(copy.successToast, 'success', 4500);
                window.dispatchEvent(new CustomEvent('pb:admin-unlocked', {
                    detail: { username, account: PBWorkbench.getAccount() }
                }));
                await applyRouteFromLocation({
                    replaceHistory: true,
                    skipTransition: true,
                    skipFocus: true,
                    autoRunQuery: true
                });
                return { status: 'success', username, token: newTok };
            } catch (err) {
                showToast((err && err.message) || copy.rotateFailed, 'error');
                return null;
            } finally {
                rotateSeedInFlight = null;
                setRotateBannerBusy(false);
            }
        })();

        rotateSeedInFlight = task;
        return task;
    }

    function updateSeedSecurityBanner(account) {
        if (securitySeedBanner) {
            const needsHardening = Boolean(account && (account.has_default_token || !account.has_password));
            securitySeedBanner.hidden = !needsHardening;
        }
        updateGesSeedTokenBanner(account);
    }

    const CONTEXT_BAR_TAB_IDS = new Set([
        'codeGraphTab',
        'sourcesHubTab',
        'compareTab',
        'kbTab'
    ]);

    function getAllowedProjectsForAccount(acct = currentAccount) {
        if (!acct) return null;
        const role = String(acct.role || '').trim().toLowerCase();
        if (role === 'admin') return null;
        const rawAllowed = Array.isArray(acct.allowed_projects)
            ? acct.allowed_projects.join(',')
            : String(acct.allowed_projects || '').trim();
        if (!rawAllowed || rawAllowed === '*') return null;
        if (rawAllowed === '__none__') return [];
        const parsed = rawAllowed.split(',').map(s => s.trim()).filter(Boolean);
        if (parsed.includes('*')) return null;
        const unique = Array.from(new Set(parsed));
        const primary = String(acct.primary_project_id || '').trim();
        if (primary && unique.includes(primary)) {
            return [primary, ...unique.filter(p => p !== primary)];
        }
        if (primary && unique.length === 0) {
            return [primary];
        }
        return unique;
    }

    function isProjectAllowedForAccount(projectId, acct = currentAccount) {
        const clean = String(projectId || '').trim();
        if (!clean) return false;
        const allowedList = getAllowedProjectsForAccount(acct);
        if (allowedList === null) return true;
        return allowedList.includes(clean);
    }

    function enforceAllowedProjectSelection(acct = currentAccount) {
        const allowedList = getAllowedProjectsForAccount(acct);
        if (!allowedList || allowedList.length === 0) {
            return;
        }
        const storedProj = (localStorage.getItem('activeProject') || '').trim();
        const selectVal = (currentProjectSelect?.value || '').trim();
        let targetProj = allowedList[0];
        if (selectVal && allowedList.includes(selectVal)) {
            targetProj = selectVal;
        } else if (storedProj && allowedList.includes(storedProj)) {
            targetProj = storedProj;
        }
        if (currentProjectSelect) {
            const existing = new Set(Array.from(currentProjectSelect.options).map(o => o.value));
            allowedList.forEach(pid => {
                if (!existing.has(pid)) {
                    const opt = document.createElement('option');
                    opt.value = pid;
                    opt.textContent = pid;
                    currentProjectSelect.appendChild(opt);
                    existing.add(pid);
                }
            });
            Array.from(currentProjectSelect.options).forEach(opt => {
                if (!allowedList.includes(opt.value)) {
                    opt.remove();
                }
            });
            currentProjectSelect.value = targetProj;
        }
        localStorage.setItem('activeProject', targetProj);
        recalculateActiveUser({ skipHistorySync: true });
    }

    let copilotPolishObserver = null;
    function applyCopilotCompactPolish() {
        const root = document.getElementById('pmCopilotRoot');
        if (!root) return;
        const isEn = String(getLocale() || 'vi').toLowerCase() === 'en';
        const titleEl = root.querySelector('.pcop-title');
        if (titleEl && /Workspace Copilot|Trợ lý Dự án/i.test(titleEl.textContent || '')) {
            titleEl.innerHTML = `<i class="fa-solid fa-wand-magic-sparkles" aria-hidden="true" style="color:var(--brand);"></i> ${isEn ? 'AI Knowledge Chat' : 'Hỏi đáp Tri thức'}`;
        }
        const tabLabels = isEn
            ? { qa: 'Q&A', doc: 'Write Docs', qc: 'Test Cases' }
            : { qa: 'Hỏi đáp', doc: 'Viết Tài liệu', qc: 'Sinh Test Case' };
        root.querySelectorAll('.pcop-subnav-btn[data-pcop-tab]').forEach(btn => {
            const tabKey = btn.getAttribute('data-pcop-tab');
            const label = tabLabels[tabKey];
            if (!label) return;
            const icon = btn.querySelector('i');
            const currentText = (btn.textContent || '').trim();
            if (currentText !== label) {
                if (icon) {
                    const iconClone = icon.cloneNode(true);
                    btn.innerHTML = '';
                    btn.appendChild(iconClone);
                    btn.appendChild(document.createTextNode(' ' + label));
                } else {
                    btn.textContent = label;
                }
            }
        });
    }

    function ensureCopilotPolishObserver() {
        if (copilotPolishObserver || typeof MutationObserver !== 'function') return;
        const root = document.getElementById('pmCopilotRoot');
        if (!root) return;
        copilotPolishObserver = new MutationObserver(() => {
            applyCopilotCompactPolish();
        });
        copilotPolishObserver.observe(root, { childList: true, subtree: true });
        applyCopilotCompactPolish();
    }

    const gesHomeState = {
        memoriesCount: null,
        factsCount: null,
        rolesCount: null,
        membersCount: null,
        upstreamsTotal: null,
        upstreamsOnline: null,
        gatewayReady: null
    };

    let avatarMenuOpen = false;
    let gesHomeLoading = false;

    function getDefaultHomePath(account = currentAccount) {
        if (PBWorkbench.isPortalOnly()) return '/app/portal';
        const mrole = getEffectiveProjectMembershipRole(account, getActiveProjectIdOrFallback());
        if (mrole === 'kb_reader' || mrole === 'doc_reader') {
            return '/app/docs';
        }
        return getPersonaDefaultRoute(account || 'developer');
    }

    function closeAvatarMenu({ restoreFocus = false } = {}) {
        avatarMenuOpen = false;
        if (gesAvatarMenu) gesAvatarMenu.hidden = true;
        if (gesAvatarMenuBtn) {
            gesAvatarMenuBtn.setAttribute('aria-expanded', 'false');
            if (restoreFocus) gesAvatarMenuBtn.focus();
        }
    }

    function updateAvatarIdentity(account) {
        const displayName = toDisplayText(account?.display_name || account?.username, 'unknown');
        const effectiveRole = resolveEffectiveRole(account);
        const roleLabel = getPersonaLabel(effectiveRole);
        if (userAvatarInitials) userAvatarInitials.textContent = computeInitials(account);
        if (userProfileName) userProfileName.textContent = displayName;
        if (userProfileRole) userProfileRole.textContent = roleLabel;
        if (gesAvatarDisplayName) gesAvatarDisplayName.textContent = displayName;
        if (gesAvatarRoleBadge) gesAvatarRoleBadge.textContent = roleLabel;
    }

    function renderGesHomePanel() {
        if (!gesHomePanel) return;
        const isEn = String(getLocale() || 'vi').toLowerCase() === 'en';
        const effectiveRole = resolveEffectiveRole(currentAccount);
        const { baseProject } = getProjectContext();
        const displayName = toDisplayText(currentAccount?.display_name || currentAccount?.username, isEn ? 'Workspace User' : 'Thành viên');
        const projectLabel = baseProject || 'default';
        const roleLabel = getPersonaLabel(effectiveRole);
        const memVal = gesHomeState.memoriesCount !== null ? String(gesHomeState.memoriesCount) : '—';
        const factVal = gesHomeState.factsCount !== null ? String(gesHomeState.factsCount) : '—';
        const rolesVal = gesHomeState.rolesCount !== null ? `${gesHomeState.rolesCount}` : '10';
        const membersVal = gesHomeState.membersCount !== null ? `${gesHomeState.membersCount}` : '—';
        const gwLabel = gesHomeState.gatewayReady === true
            ? (isEn ? `Online (${gesHomeState.upstreamsOnline}/${gesHomeState.upstreamsTotal})` : `Sẵn sàng (${gesHomeState.upstreamsOnline}/${gesHomeState.upstreamsTotal})`)
            : (gesHomeState.gatewayReady === false
                ? (isEn ? 'Not connected' : 'Chưa kết nối')
                : (isEn ? 'Ready to configure' : 'Chưa kiểm tra'));
        const gwStateClass = gesHomeState.gatewayReady === true ? 'is-done' : '';
        const docsStateClass = Number(gesHomeState.memoriesCount || 0) > 0 ? 'is-done' : '';
        const rolesStateClass = Number(gesHomeState.rolesCount || 0) > 0 ? 'is-done' : '';
        const membersStateClass = Number(gesHomeState.membersCount || 0) > 0 ? 'is-done' : '';

        const heroHtml = `
            <div class="ges-home-hero">
                <div class="ges-home-hero-copy">
                    <span class="ges-home-role-chip">${escapeHTML(roleLabel)}</span>
                    <h2 class="ges-home-greeting">${isEn ? `Welcome back, ${escapeHTML(displayName)}` : `Xin chào, ${escapeHTML(displayName)}`}</h2>
                    <p class="ges-home-subtitle">${
                        effectiveRole === 'admin'
                            ? (isEn ? 'Configure your internal AI Gateway, knowledge base, 10 MCP role profiles, and live sessions from one calm command center.' : 'Thiết lập AI Gateway nội bộ, kho tri thức, 10 vai trò MCP và giám sát đội ngũ từ một trung tâm điều hành gọn gàng.')
                            : (effectiveRole === 'pm'
                                ? (isEn ? 'Manage your project knowledge, invite team members, and export CodeVista kits in seconds.' : 'Theo dõi kho tri thức, thêm thành viên vào dự án và xuất bộ kết nối CodeVista nhanh chóng.')
                                : (isEn ? 'Jump straight into AI chat, project documentation, or connecting CodeVista IDE.' : 'Truy cập nhanh Hỏi đáp AI, tài liệu dự án hoặc kết nối CodeVista IDE.'))
                    }</p>
                </div>
                <div class="ges-home-project-badge">
                    <i class="fa-solid fa-folder-tree" aria-hidden="true"></i>
                    <span>${isEn ? 'Active project' : 'Dự án đang chọn'}: <strong>${escapeHTML(projectLabel)}</strong></span>
                </div>
            </div>
        `;

        if (effectiveRole === 'admin') {
            gesHomePanel.innerHTML = `
                ${heroHtml}
                <div class="ges-home-kpis" aria-label="${isEn ? 'Summary metrics' : 'Chỉ số tổng quan'}">
                    <article class="ges-home-kpi-card card">
                        <span class="ges-kpi-label">${isEn ? 'Documents & Knowledge' : 'Tài liệu'}</span>
                        <strong class="ges-kpi-value mono-num">${escapeHTML(memVal)}</strong>
                        <span class="ges-kpi-meta">${isEn ? 'Indexed chunks & docs' : 'Đoạn tri thức & tài liệu'}</span>
                    </article>
                    <article class="ges-home-kpi-card card">
                        <span class="ges-kpi-label">${isEn ? 'Source Code Nodes' : 'Source Code Nodes'}</span>
                        <strong class="ges-kpi-value mono-num">${escapeHTML(factVal)}</strong>
                        <span class="ges-kpi-meta">${isEn ? 'Code-to-doc links & facts' : 'Liên kết code & tài liệu'}</span>
                    </article>
                    <article class="ges-home-kpi-card card">
                        <span class="ges-kpi-label">${isEn ? 'Members / Roles' : 'Thành viên / Roles'}</span>
                        <strong class="ges-kpi-value mono-num">${escapeHTML(membersVal)} / ${escapeHTML(rolesVal)}</strong>
                        <span class="ges-kpi-meta">${isEn ? 'Active users & role profiles' : 'Nhân sự & vai trò MCP'}</span>
                    </article>
                    <article class="ges-home-kpi-card card">
                        <span class="ges-kpi-label">${isEn ? 'Gateway Status' : 'Trạng thái Gateway'}</span>
                        <strong class="ges-kpi-value ges-kpi-value-sm">${escapeHTML(gwLabel)}</strong>
                        <span class="ges-kpi-meta">${isEn ? 'Mac Mini / Local LLM' : 'Mac Mini / LLM nội bộ'}</span>
                    </article>
                </div>

                <section class="ges-home-checklist-wrap card" aria-labelledby="gesChecklistHeading">
                    <div class="ges-home-section-head">
                        <h3 id="gesChecklistHeading"><i class="fa-solid fa-list-check" aria-hidden="true"></i> ${isEn ? '4-Step ODC Setup Checklist' : 'Lộ trình 4 bước thiết lập ODC'}</h3>
                        <span class="ges-home-section-hint">${isEn ? 'Click any step to open directly' : 'Nhấn từng bước để mở trực tiếp'}</span>
                    </div>
                    <div class="ges-home-checklist">
                        <a href="/app/admin/gateway" data-route="/app/admin/gateway" data-route-link class="ges-checklist-item ${gwStateClass}">
                            <span class="ges-checklist-num mono-num">1</span>
                            <span class="ges-checklist-copy">
                                <strong>${isEn ? 'Connect internal LLM (Mac Mini)' : '1. Kết nối LLM nội bộ (Mac Mini)'}</strong>
                                <span>${isEn ? 'Add upstream endpoints, test connectivity, and sync available models.' : 'Thêm upstream Mac Mini / vLLM, kiểm tra kết nối và đồng bộ model.'}</span>
                            </span>
                            <span class="ges-checklist-status">${escapeHTML(gwLabel)}</span>
                        </a>
                        <a href="/app/docs" data-route="/app/docs" data-route-link class="ges-checklist-item ${docsStateClass}">
                            <span class="ges-checklist-num mono-num">2</span>
                            <span class="ges-checklist-copy">
                                <strong>${isEn ? 'Manage Projects & Ingest Knowledge' : '2. Quản lý Dự án & Nạp tri thức'}</strong>
                                <span>${isEn ? 'Upload PRD, specs, and architecture docs for grounded AI answers.' : 'Tải lên tài liệu nghiệp vụ, kiến trúc và đồng bộ mã nguồn dự án.'}</span>
                            </span>
                            <span class="ges-checklist-status">${escapeHTML(memVal)} ${isEn ? 'items' : 'mục'}</span>
                        </a>
                        <a href="/app/admin/gateway?tab=roles" class="ges-checklist-item ${rolesStateClass}">
                            <span class="ges-checklist-num mono-num">3</span>
                            <span class="ges-checklist-copy">
                                <strong>${isEn ? 'Configure 10 Roles & MCP for CodeVista' : '3. Cấu hình 10 Vai trò & MCP cho CodeVista'}</strong>
                                <span>${isEn ? 'Tune tool scopes, model aliases, and MCP bindings per team role.' : 'Thiết lập quyền công cụ, model và liên kết MCP cho từng vai trò.'}</span>
                            </span>
                            <span class="ges-checklist-status">${escapeHTML(rolesVal)} ${isEn ? 'roles' : 'vai trò'}</span>
                        </a>
                        <a href="/app/pm/team" data-route="/app/pm/team" data-route-link class="ges-checklist-item ${membersStateClass}">
                            <span class="ges-checklist-num mono-num">4</span>
                            <span class="ges-checklist-copy">
                                <strong>${isEn ? 'Invite PM / Dev & Monitor Live Sessions' : '4. Mời PM / Dev & Giám sát Phiên Live'}</strong>
                                <span>${isEn ? 'Provision member accounts, issue CodeVista kits, and track live traffic.' : 'Tạo tài khoản thành viên, cấp kit CodeVista và theo dõi phiên live.'}</span>
                            </span>
                            <span class="ges-checklist-status">${membersVal !== '—' ? `${escapeHTML(membersVal)} ${isEn ? 'users' : 'thành viên'}` : (isEn ? 'Open Team' : 'Mở Đội ngũ')}</span>
                        </a>
                    </div>
                </section>

                <div class="ges-quick-actions" aria-label="${isEn ? 'Quick actions' : 'Thao tác nhanh'}">
                    <a href="/app/copilot" data-route="/app/copilot" data-route-link class="ges-quick-action-card card">
                        <i class="fa-solid fa-wand-magic-sparkles" aria-hidden="true"></i>
                        <strong>${isEn ? 'AI Knowledge Chat' : 'Hỏi đáp tri thức AI'}</strong>
                        <span>${isEn ? 'Ask grounded questions with citations.' : 'Tra cứu nhanh kèm trích dẫn tài liệu.'}</span>
                    </a>
                    <a href="/app/admin/gateway?tab=live" class="ges-quick-action-card card">
                        <i class="fa-solid fa-signal" aria-hidden="true"></i>
                        <strong>${isEn ? 'Live Sessions & Queue' : 'Phiên Live & Hàng đợi'}</strong>
                        <span>${isEn ? 'Monitor active LLM calls across teams.' : 'Giám sát yêu cầu AI đang chạy.'}</span>
                    </a>
                    <a href="/app/admin/audit" data-route="/app/admin/audit" data-route-link class="ges-quick-action-card card">
                        <i class="fa-solid fa-file-shield" aria-hidden="true"></i>
                        <strong>${isEn ? 'Security & Audit Logs' : 'Bảo mật & Audit'}</strong>
                        <span>${isEn ? 'Inspect DLP events and access logs.' : 'Xem nhật ký truy cập và DLP.'}</span>
                    </a>
                </div>
            `;
            return;
        }

        if (effectiveRole === 'pm') {
            gesHomePanel.innerHTML = `
                ${heroHtml}
                <div class="ges-home-kpis" aria-label="${isEn ? 'Project summary' : 'Thống kê dự án'}">
                    <article class="ges-home-kpi-card card">
                        <span class="ges-kpi-label">${isEn ? 'Documents' : 'Tài liệu'}</span>
                        <strong class="ges-kpi-value mono-num">${escapeHTML(memVal)}</strong>
                        <span class="ges-kpi-meta">${isEn ? 'Indexed project knowledge' : 'Tài liệu đã lập chỉ mục'}</span>
                    </article>
                    <article class="ges-home-kpi-card card">
                        <span class="ges-kpi-label">${isEn ? 'Code & Doc Links' : 'Liên kết Code & Tài liệu'}</span>
                        <strong class="ges-kpi-value mono-num">${escapeHTML(factVal)}</strong>
                        <span class="ges-kpi-meta">${isEn ? 'Traceability graph nodes' : 'Nút đồ thị truy vết'}</span>
                    </article>
                    <article class="ges-home-kpi-card card">
                        <span class="ges-kpi-label">${isEn ? 'Team Members' : 'Thành viên đội ngũ'}</span>
                        <strong class="ges-kpi-value mono-num">${escapeHTML(membersVal)}</strong>
                        <span class="ges-kpi-meta">${isEn ? 'Managed in Team & MCP' : 'Quản lý tại Đội ngũ & MCP'}</span>
                    </article>
                </div>

                <div class="ges-quick-actions ges-quick-actions-3" aria-label="${isEn ? 'PM Quick Actions' : 'Thao tác nhanh cho PM'}">
                    <a href="/app/copilot" data-route="/app/copilot" data-route-link class="ges-quick-action-card card">
                        <i class="fa-solid fa-wand-magic-sparkles" aria-hidden="true"></i>
                        <strong>${isEn ? 'AI Knowledge Chat' : 'Hỏi đáp tri thức AI'}</strong>
                        <span>${isEn ? 'Query project docs, specs, and status with citations.' : 'Tra cứu nhanh PRD, thiết kế và tiến độ dự án kèm trích dẫn.'}</span>
                    </a>
                    <a href="/app/pm/team" data-route="/app/pm/team" data-route-link class="ges-quick-action-card card">
                        <i class="fa-solid fa-users-gear" aria-hidden="true"></i>
                        <strong>${isEn ? 'Add Members & Export CodeVista Kit' : 'Thêm thành viên & Xuất kit CodeVista'}</strong>
                        <span>${isEn ? 'Assign roles, issue keys, and share setup packs.' : 'Phân vai trò, cấp khóa truy cập và gửi gói cài đặt IDE.'}</span>
                    </a>
                    <a href="/app/docs" data-route="/app/docs" data-route-link class="ges-quick-action-card card">
                        <i class="fa-solid fa-file-arrow-up" aria-hidden="true"></i>
                        <strong>${isEn ? 'Ingest Documents / Source Code' : 'Nạp Tài liệu / Source Code'}</strong>
                        <span>${isEn ? 'Upload PDFs, specs, or connect repository sources.' : 'Tải lên tài liệu nghiệp vụ, kiến trúc hoặc kết nối mã nguồn.'}</span>
                    </a>
                </div>
            `;
            return;
        }

        gesHomePanel.innerHTML = `
            ${heroHtml}
            <div class="ges-quick-actions ges-quick-actions-3" aria-label="${isEn ? 'Quick Actions' : 'Thao tác nhanh'}">
                <a href="/app/copilot" data-route="/app/copilot" data-route-link class="ges-quick-action-card card">
                    <i class="fa-solid fa-wand-magic-sparkles" aria-hidden="true"></i>
                    <strong>${isEn ? 'AI Knowledge Chat' : 'Hỏi đáp AI'}</strong>
                    <span>${isEn ? 'Ask about code, specs, and docs.' : 'Hỏi đáp nhanh theo code và tài liệu dự án.'}</span>
                </a>
                <a href="/app/docs" data-route="/app/docs" data-route-link class="ges-quick-action-card card">
                    <i class="fa-solid fa-file-lines" aria-hidden="true"></i>
                    <strong>${isEn ? 'Project Documentation' : 'Tài liệu dự án'}</strong>
                    <span>${isEn ? 'Browse approved specifications and guides.' : 'Đọc và tra cứu tài liệu chính thức.'}</span>
                </a>
                <a href="/app/onboarding" data-route="/app/onboarding" data-route-link class="ges-quick-action-card card">
                    <i class="fa-solid fa-plug" aria-hidden="true"></i>
                    <strong>${isEn ? 'Connect CodeVista' : 'Kết nối CodeVista'}</strong>
                    <span>${isEn ? 'Download your IDE MCP configuration kit.' : 'Cài đặt kết nối AI Gateway cho IDE của bạn.'}</span>
                </a>
            </div>
        `;
    }

    async function loadGesHomeSummary() {
        if (gesHomeLoading || !currentAccount || PBWorkbench.isPortalOnly()) return;
        gesHomeLoading = true;
        const isAdmin = userRole === 'admin';
        const canManageTeam = isAdmin || PBWorkbench.hasCapability('iam:manage_team');

        try {
            const tasks = [];
            if (isAdmin) {
                tasks.push(
                    PBWorkbench.apiFetch('/admin/gateway/upstreams', { silentAuth: true })
                        .then(async (res) => {
                            if (!res.ok) return;
                            const data = await res.json();
                            const list = Array.isArray(data?.upstreams) ? data.upstreams : (Array.isArray(data) ? data : []);
                            gesHomeState.upstreamsTotal = list.length;
                            const online = list.filter(u => {
                                const st = String(u?.status || u?.health_status || u?.last_test_status || '').toLowerCase();
                                const isExplicitDown = st === 'down' || st === 'offline' || st === 'error' || st === 'unhealthy' || st === 'unreachable' || u?.healthy === false;
                                return !isExplicitDown && (st === 'healthy' || st === 'online' || st === 'ok' || st === 'reachable' || u?.healthy === true || (st === '' && u?.enabled !== false));
                            }).length;
                            gesHomeState.upstreamsOnline = online;
                            gesHomeState.gatewayReady = list.length > 0 && online > 0;
                        })
                        .catch(() => {})
                );
                tasks.push(
                    PBWorkbench.apiFetch('/admin/gateway/roles', { silentAuth: true })
                        .then(async (res) => {
                            if (!res.ok) return;
                            const data = await res.json();
                            const list = Array.isArray(data?.roles) ? data.roles : (Array.isArray(data) ? data : []);
                            gesHomeState.rolesCount = list.length;
                        })
                        .catch(() => {})
                );
            }
            if (canManageTeam) {
                tasks.push(
                    PBWorkbench.apiFetch('/pm/team/users', { silentAuth: true })
                        .then(async (res) => {
                            if (!res.ok) return;
                            const data = await res.json();
                            const list = Array.isArray(data?.users) ? data.users : (Array.isArray(data?.items) ? data.items : (Array.isArray(data) ? data : []));
                            gesHomeState.membersCount = list.length;
                        })
                        .catch(() => {})
                );
            }
            await Promise.all(tasks);
        } finally {
            gesHomeLoading = false;
            renderGesHomePanel();
        }
    }

    async function refreshCurrentAccount() {
        try {
            const res = await fetch('/auth/me', { credentials: 'same-origin' });
            if (!res.ok) return currentAccount;
            const data = await res.json();
            const acct = data?.account || data;
            if (acct && typeof acct === 'object') {
                currentAccount = acct;
                userRole = (acct.role || 'reader').toLowerCase();
                document.documentElement.setAttribute('data-pb-role', userRole);
                enforceAllowedProjectSelection(currentAccount);
                updateAvatarIdentity(acct);
                applyRoleRestrictions();
                updateSeedSecurityBanner(currentAccount);
                PBWorkbench.notifyAccountChanged(currentAccount);
                renderGesHomePanel();
            }
            return PBWorkbench.getAccount();
        } catch (_) {
            return PBWorkbench.getAccount();
        }
    }

    async function handleSuccessfulLogin(userData, tokenOverride = '', { fromInitialVerify = false, manualTokenLogin = false } = {}) {
        const account = userData.account || {};
        currentAccount = account;
        userRole = (account.role || 'reader').toLowerCase();
        document.documentElement.setAttribute('data-pb-role', userRole);

        // Keep HttpOnly cookie sessions out of localStorage; hold manual PAT/API key in memory only if needed
        const isCookieSession = account.auth_method === 'session' || (!manualTokenLogin && !tokenOverride);
        if (isCookieSession) {
            setStoredToken('', { cookieSessionActive: true });
        } else if (manualTokenLogin && tokenOverride) {
            setStoredToken(tokenOverride, { cookieSessionActive: false });
        }

        // CRITICAL: Enforce allowed project BEFORE notifying subscribers (prevents /notifications/feed 403 storm)
        enforceAllowedProjectSelection(account);

        updateAvatarIdentity(account);
        if (userProfileWidget) userProfileWidget.style.display = 'flex';
        closeAvatarMenu();

        if (currentUser) {
            currentUser.value = account.username || '';
            currentUser.disabled = true;
            localStorage.setItem('currentUser', account.username || '');
        }

        const resolvedNext = getPendingNextFromUrl();
        pendingNextUrl = '';

        const portalOnly = PBWorkbench.isPortalOnly();
        const defaultHomePath = getDefaultHomePath(account);

        if (!fromInitialVerify) {
            let safeNext = '';
            if (resolvedNext && !portalOnly) {
                try {
                    const nextUrl = new URL(resolvedNext, window.location.origin);
                    const nextRoute = getRouteByPath(normalizePathname(nextUrl.pathname));
                    if (canAccessRoute(nextRoute)) {
                        safeNext = resolvedNext;
                    }
                } catch (_) {
                    safeNext = '';
                }
            }
            const candidateDest = safeNext || buildContextualHref(defaultHomePath);
            const targetDestination = portalOnly ? buildContextualHref('/app/portal') : candidateDest;
            window.history.replaceState({}, '', targetDestination);
            try {
                const destUrl = new URL(targetDestination, window.location.origin);
                const urlProj = (destUrl.searchParams.get('project') || '').trim();
                const urlBr = (destUrl.searchParams.get('branch') || '').trim();
                if (urlProj && isProjectAllowedForAccount(urlProj, account)) {
                    localStorage.setItem('activeProject', urlProj);
                    if (urlBr) localStorage.setItem(`branch_${urlProj}`, urlBr === 'all' ? '%' : urlBr);
                }
            } catch (_) {
                // ignore
            }
            enforceAllowedProjectSelection(account);
        }

        applyRoleRestrictions();
        updateSeedSecurityBanner(account);
        PBWorkbench.notifyAccountChanged(currentAccount);

        if (loginScreen) loginScreen.style.display = 'none';
        setAppShellInert(false);
        if (dashboardContainer) dashboardContainer.style.display = 'grid';

        if (!isInitialized) {
            isInitialized = true;
            await initWorkbench();
        } else {
            await applyRouteFromLocation({ replaceHistory: true, skipTransition: true, skipFocus: true, autoRunQuery: true });
        }
    }

    const KB_READER_ALLOWED_PATHS = new Set(['/app/docs', '/app/copilot', '/app/graph/explorer', '/app/settings/profile']);
    const DOC_READER_ALLOWED_PATHS = new Set(['/app/docs', '/app/copilot', '/app/settings/profile']);

    function canAccessRoute(route) {
        if (!route) return false;
        const isAdmin = userRole === 'admin';
        if (PBWorkbench.isPortalOnly()) {
            return Boolean(route.portalAllowed);
        }
        if (route.adminOnly) {
            return isAdmin;
        }
        if (isAdmin) {
            return true;
        }
        const mrole = getActiveProjectMembershipRole();
        if (mrole === 'doc_reader') {
            return DOC_READER_ALLOWED_PATHS.has(route.path);
        }
        if (mrole === 'kb_reader') {
            return KB_READER_ALLOWED_PATHS.has(route.path);
        }
        if (mrole === 'lead' && route.path === '/app/pm/team') {
            return true;
        }
        const acct = PBWorkbench.getAccount();
        const normalizeRoleAlias = (raw) => {
            const k = String(raw || '').trim().toLowerCase();
            return k === 'tester' ? 'qc' : k;
        };
        const activePersona = normalizeRoleAlias(acct?.active_persona || acct?.primary_persona);
        const primaryPersona = normalizeRoleAlias(acct?.primary_persona || activePersona);
        if (Array.isArray(route.denyPersonas) && (route.denyPersonas.includes(activePersona) || route.denyPersonas.includes(primaryPersona))) {
            return false;
        }
        if (Array.isArray(route.requiredCapabilities) && route.requiredCapabilities.length > 0) {
            if (route.requiredCapabilities.some(cap => PBWorkbench.hasCapability(cap))) {
                return true;
            }
            const caps = Array.isArray(acct?.capabilities) ? acct.capabilities : [];
            if (caps.length === 0 && Array.isArray(route.allowEmptyCapsPersonas) && route.allowEmptyCapsPersonas.includes(activePersona)) {
                return true;
            }
            return false;
        }
        return true;
    }

    function applyRoleRestrictions() {
        const isAdmin = userRole === 'admin';
        const isReader = isEffectiveProjectReader();

        if (btnTabAuth) {
            btnTabAuth.hidden = !isAdmin;
            btnTabAuth.style.display = isAdmin ? 'flex' : 'none';
        }
        if (btnTabAdminGateway) {
            const allowGateway = canAccessRoute(getRouteByPath('/app/admin/gateway'));
            btnTabAdminGateway.hidden = !allowGateway;
            btnTabAdminGateway.style.display = allowGateway ? 'flex' : 'none';
        }
        if (btnTabPmTeam) {
            const allowPmTeam = canAccessRoute(getRouteByPath('/app/pm/team'));
            btnTabPmTeam.hidden = !allowPmTeam;
            btnTabPmTeam.style.display = allowPmTeam ? 'flex' : 'none';
        }
        if (btnTabAuditConsole) {
            const allowAudit = canAccessRoute(getRouteByPath('/app/admin/audit'));
            btnTabAuditConsole.hidden = !allowAudit;
            btnTabAuditConsole.style.display = allowAudit ? 'flex' : 'none';
        }
        if (btnTabOnboarding) {
            const allowOnboarding = canAccessRoute(getRouteByPath('/app/onboarding'));
            btnTabOnboarding.hidden = !allowOnboarding;
            btnTabOnboarding.style.display = allowOnboarding ? 'flex' : 'none';
        }
        if (btnTabWorkflows) {
            const allowWorkflows = canAccessRoute(getRouteByPath('/app/workflows'));
            btnTabWorkflows.hidden = !allowWorkflows;
            btnTabWorkflows.style.display = allowWorkflows ? 'flex' : 'none';
        }
        if (btnTabProfile) {
            btnTabProfile.hidden = false;
            btnTabProfile.style.display = 'flex';
        }

        const addMemoryBox = document.querySelector('.add-memory-box');
        const uploadDocBox = document.querySelector('.upload-doc-box');
        const dangerZone = document.querySelector('.danger-zone');
        const projectRegCard = projectProvisionCard || document.querySelector('#projectRegistryTab .auth-layout > .card:first-child');
        const projectRegForm = document.getElementById('projectRegistryForm');

        if (addMemoryBox) addMemoryBox.style.display = isReader ? 'none' : 'flex';
        if (uploadDocBox) uploadDocBox.style.display = isReader ? 'none' : 'flex';
        if (dangerZone) dangerZone.style.display = isReader ? 'none' : 'flex';
        if (btnAddProject) btnAddProject.style.display = isReader ? 'none' : 'inline-flex';
        if (btnRunBuildKb) btnRunBuildKb.style.display = isReader ? 'none' : 'inline-flex';
        if (btnScanKbFolderRag) btnScanKbFolderRag.style.display = isReader ? 'none' : 'inline-flex';
        if (btnKbAutoDiscover) btnKbAutoDiscover.style.display = isReader ? 'none' : 'inline-flex';
        if (btnKbAddLayoutRow) btnKbAddLayoutRow.style.display = isReader ? 'none' : 'inline-flex';
        if (btnKbSaveLayout) btnKbSaveLayout.style.display = isReader ? 'none' : 'inline-flex';
        if (kbPreserveDocFolders) kbPreserveDocFolders.disabled = isReader;
        if (kbSkipHeavyOcr) kbSkipHeavyOcr.disabled = isReader;
        renderKbLayoutTable();
        renderKbBuildJobsBar();
        if (projectRegCard) projectRegCard.classList.toggle('is-hidden', isReader);
        if (projectRegForm) projectRegForm.classList.toggle('is-hidden', isReader);
        document.querySelectorAll('.btn-new-branch-schema, .btn-drop-branch-schema, .btn-drop-project-db').forEach(btn => {
            btn.classList.toggle('is-hidden', isReader);
        });

        const activeContentEl = document.querySelector('.tab-content.active');
        const activeRouteObj = activeContentEl ? getRouteByTabId(activeContentEl.id) : null;
        if (activeRouteObj && activeRouteObj.tabId === activeContentEl.id && !canAccessRoute(activeRouteObj)) {
            const fallbackHome = getDefaultHomePath(currentAccount);
            const safeDest = fallbackHome !== activeRouteObj.path ? fallbackHome : (PBWorkbench.isPortalOnly() ? '/app/portal' : '/app/overview');
            navigateTo(safeDest, { replace: true });
        } else if (isInitialized) {
            renderDomainSubnav(getRouteByPath(activeRoutePath));
        }
    }

    if (passwordLoginForm) {
        passwordLoginForm.addEventListener('submit', async (e) => {
            e.preventDefault();
            const identifier = (loginIdentifier?.value || '').trim();
            const password = loginPassword?.value || '';
            const remember_me = Boolean(loginRememberMe?.checked);
            if (!identifier || !password) return;

            clearLoginFeedback();
            if (btnPasswordLoginSubmit) {
                btnPasswordLoginSubmit.disabled = true;
                btnPasswordLoginSubmit.innerHTML = '<span>Đang đăng nhập...</span> <i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i>';
            }

            try {
                const res = await fetch('/auth/login', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ identifier, password, remember_me })
                });
                if (!res.ok) {
                    throw new Error(await extractErrorMessage(res, 'Tên đăng nhập, email hoặc mật khẩu không đúng.'));
                }
                const data = await res.json();
                if (loginPassword) loginPassword.value = '';
                handleSuccessfulLogin(data, '', { manualTokenLogin: false });
                showToast(`Đã đăng nhập: ${data.account?.username || identifier}`, 'success');
            } catch (err) {
                showLoginError(err.message);
            } finally {
                if (btnPasswordLoginSubmit) {
                    btnPasswordLoginSubmit.disabled = false;
                    btnPasswordLoginSubmit.innerHTML = '<span>Đăng nhập</span> <i class="fa-solid fa-right-to-bracket" aria-hidden="true"></i>';
                }
            }
        });
    }

    if (loginForm) {
        loginForm.addEventListener('submit', async (e) => {
            e.preventDefault();
            const token = (loginToken?.value || '').trim();
            if (!token) return;

            clearLoginFeedback();
            if (btnLoginSubmit) {
                btnLoginSubmit.disabled = true;
                btnLoginSubmit.innerHTML = '<span>Đang đăng nhập...</span> <i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i>';
            }

            try {
                const res = await fetch('/auth/login', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ token })
                });
                if (!res.ok) {
                    throw new Error(await extractErrorMessage(res, 'Token truy cập không hợp lệ.'));
                }
                const data = await res.json();
                if (loginToken) loginToken.value = '';
                handleSuccessfulLogin(data, token, { manualTokenLogin: true });
                showToast(`Đã đăng nhập: ${data.account?.username || 'user'}`, 'success');
            } catch (err) {
                showLoginError(err.message);
            } finally {
                if (btnLoginSubmit) {
                    btnLoginSubmit.disabled = false;
                    btnLoginSubmit.innerHTML = '<span>Đăng nhập bằng Token</span> <i class="fa-solid fa-key" aria-hidden="true"></i>';
                }
            }
        });
    }

    if (registerForm) {
        registerForm.addEventListener('submit', async (e) => {
            e.preventDefault();
            const usernameOk = syncFieldValidationState(regUsername, true);
            const emailOk = !regEmail?.value.trim() || syncFieldValidationState(regEmail, true);
            const pwOk = syncFieldValidationState(regPassword, true);
            if (!usernameOk || !emailOk || !pwOk) return;

            const username = (regUsername?.value || '').trim();
            const display_name = (regDisplayName?.value || '').trim() || null;
            const email = (regEmail?.value || '').trim() || null;
            const password = regPassword?.value || '';

            clearLoginFeedback();
            if (btnRegisterSubmit) {
                btnRegisterSubmit.disabled = true;
                btnRegisterSubmit.innerHTML = '<span>Đang tạo tài khoản...</span> <i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i>';
            }

            try {
                const res = await fetch('/auth/register', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ username, display_name, email, password })
                });
                if (!res.ok) {
                    throw new Error(await extractErrorMessage(res, 'Đăng ký tài khoản thất bại.'));
                }
                const data = await res.json();
                registerForm.reset();
                handleSuccessfulLogin(data, '', { manualTokenLogin: false });
                showToast(`Chào mừng, ${data.account?.username || username}!`, 'success');
            } catch (err) {
                showLoginError(err.message);
            } finally {
                if (btnRegisterSubmit) {
                    btnRegisterSubmit.disabled = false;
                    btnRegisterSubmit.innerHTML = '<span>Tạo tài khoản</span> <i class="fa-solid fa-user-plus" aria-hidden="true"></i>';
                }
            }
        });
    }

    if (loginResetForm) {
        loginResetForm.addEventListener('submit', async (e) => {
            e.preventDefault();
            clearLoginFeedback();
            const copy = getResetPasswordCopy();
            const identifier = (loginResetIdentifier?.value || '').trim();
            const recovery_code = (loginResetCode?.value || '').trim();
            const new_password = loginResetNewPassword?.value || '';
            const confirm_password = loginResetConfirmPassword?.value || '';

            if (!identifier) {
                showLoginError(copy.errIdentifierRequired);
                if (loginResetIdentifier) loginResetIdentifier.focus();
                return;
            }
            if (!recovery_code) {
                showLoginError(copy.errCodeRequired);
                if (loginResetCode) loginResetCode.focus();
                return;
            }
            if (new_password.length < 8) {
                showLoginError(copy.errPasswordMin);
                if (loginResetNewPassword) loginResetNewPassword.focus();
                return;
            }
            if (new_password !== confirm_password) {
                showLoginError(copy.errPasswordMismatch);
                if (loginResetConfirmPassword) loginResetConfirmPassword.focus();
                return;
            }

            if (loginResetSubmitBtn) {
                loginResetSubmitBtn.disabled = true;
                loginResetSubmitBtn.innerHTML = `<span>${escapeHTML(copy.resetSubmitting)}</span> <i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i>`;
            }

            try {
                const res = await fetch('/auth/reset-password/confirm', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ identifier, recovery_code, new_password })
                });

                if (!res.ok) {
                    let errDetail = '';
                    let retryAfterSec = null;
                    const retryHeader = res.headers.get('Retry-After');
                    if (retryHeader && /^\d+$/.test(retryHeader.trim())) {
                        retryAfterSec = parseInt(retryHeader.trim(), 10);
                    }
                    try {
                        const errBody = await res.json();
                        if (errBody && typeof errBody === 'object') {
                            if (typeof errBody.retry_after === 'number' || (typeof errBody.retry_after === 'string' && /^\d+$/.test(errBody.retry_after))) {
                                retryAfterSec = parseInt(String(errBody.retry_after), 10);
                            }
                            if (Array.isArray(errBody.detail)) {
                                errDetail = errBody.detail.map(item => item.msg || toDisplayText(item)).join('; ');
                            } else if (errBody.detail && typeof errBody.detail === 'object') {
                                if (errBody.detail.retry_after && !retryAfterSec) {
                                    retryAfterSec = parseInt(String(errBody.detail.retry_after), 10);
                                }
                                errDetail = toDisplayText(errBody.detail.message || errBody.detail.error || errBody.detail);
                            } else if (errBody.detail) {
                                errDetail = toDisplayText(errBody.detail);
                            } else if (errBody.message) {
                                errDetail = toDisplayText(errBody.message);
                            }
                        }
                    } catch (_) {
                        // Ignore non-JSON error body
                    }

                    if (!errDetail) {
                        if (res.status === 429) errDetail = copy.errResetRateLimited;
                        else if (res.status === 403) errDetail = copy.errResetForbidden;
                        else errDetail = copy.errResetFailed;
                    }
                    if (res.status === 429 && retryAfterSec && Number.isFinite(retryAfterSec) && retryAfterSec > 0) {
                        const alreadyMentionsRetry = /(\d+\s*(s|sec|giây|phút|min)|retry|thử lại sau)/i.test(errDetail);
                        if (!alreadyMentionsRetry) {
                            errDetail += copy.retryAfterSuffix(retryAfterSec);
                        }
                    }
                    showLoginError(errDetail);
                    return;
                }

                const data = await res.json().catch(() => ({}));
                if (loginResetCode) loginResetCode.value = '';
                if (loginResetNewPassword) {
                    loginResetNewPassword.value = '';
                    loginResetNewPassword.type = 'password';
                }
                if (loginResetConfirmPassword) loginResetConfirmPassword.value = '';
                if (loginResetTogglePw) {
                    loginResetTogglePw.setAttribute('aria-pressed', 'false');
                    const toggleIcon = loginResetTogglePw.querySelector('i');
                    if (toggleIcon) toggleIcon.className = 'fa-regular fa-eye';
                }

                closeResetPasswordPanel();
                if (loginIdentifier) loginIdentifier.value = (data?.username || identifier);
                if (loginPassword) loginPassword.value = '';
                showLoginSuccess(copy.resetSuccess);
                if (loginPassword) {
                    requestAnimationFrame(() => loginPassword.focus());
                }
            } catch (err) {
                showLoginError(err?.message || copy.errResetFailed);
            } finally {
                if (loginResetSubmitBtn) {
                    const freshCopy = getResetPasswordCopy();
                    loginResetSubmitBtn.disabled = false;
                    loginResetSubmitBtn.innerHTML = `<span data-i18n="auth.resetSubmit">${escapeHTML(freshCopy.resetSubmit)}</span> <i class="fa-solid fa-key" aria-hidden="true"></i>`;
                }
            }
        });
    }

    if (btnLogout) {
        btnLogout.addEventListener('click', async () => {
            try {
                await fetch('/auth/logout', { method: 'POST' });
            } catch (err) {
                console.warn('Logout request error:', err);
            }
            setStoredToken('');
            localStorage.removeItem('pb_admin_preview_persona');
            safeSessionStorage.removeItem('pb_admin_preview_persona');
            currentAccount = null;
            userRole = 'reader';
            document.documentElement.removeAttribute('data-pb-role');
            isInitialized = false;
            pendingNextUrl = '';
            stopTopbarGatewayHealthPolling();
            stopKbBuildJobPolling({ clearJobs: true });
            kbBuildNotifiedTerminalJobs.clear();
            kbBuildJobsProjectId = '';
            lastGatewayHealthData = null;
            updateGesSeedTokenBanner(null);
            PBWorkbench.notifyAccountChanged(null);
            closeAvatarMenu();
            if (loginToken) loginToken.value = '';
            if (loginPassword) loginPassword.value = '';
            window.history.pushState({ auth: true }, '', '/login');
            showLoginGate({ preserveAuthUrl: true });
            showToast('Signed out cleanly.', 'info', 2500);
            loadAuthConfig().catch(() => {});
        });
    }

    if (btnBannerSetPassword) {
        btnBannerSetPassword.addEventListener('click', () => {
            navigateTo(buildContextualHref('/app/settings/profile'));
            if (newPasswordInput) {
                requestAnimationFrame(() => newPasswordInput.focus());
            }
        });
    }

    // =========================================================================
    // 9. Workspace Context, URL Router (History API), Breadcrumbs & Sub-Nav
    // =========================================================================
    function getProjectContext() {
        const allowedList = getAllowedProjectsForAccount(currentAccount);
        const fallbackProj = (allowedList && allowedList.length > 0) ? allowedList[0] : 'default';
        let baseProject = (currentProjectSelect?.value || '').trim() || fallbackProj;
        if (allowedList && allowedList.length > 0 && !allowedList.includes(baseProject)) {
            baseProject = allowedList[0];
        }
        const rawSource = currentSourceSelect ? currentSourceSelect.value : activeSource;
        const cleanSource = (rawSource || '').trim();
        const sourceId = cleanSource === '*' ? '' : cleanSource;
        const rawBranch = currentBranchSelect ? currentBranchSelect.value : '';
        const branch = (!rawBranch || rawBranch === '%') ? 'main' : rawBranch;
        return { baseProject, sourceId, rawBranch, branch, scopedId: activeUser || fallbackProj };
    }

    function getActiveProjectIdOrFallback() {
        const ctx = getProjectContext();
        return (ctx && ctx.baseProject ? String(ctx.baseProject).trim() : '') || 'default';
    }

    function parseProjectSourceBranch(rawSpec) {
        const val = String(rawSpec || '').trim();
        if (!val) return { project: 'default', source: '', branch: '' };
        const colonIdx = val.indexOf(':');
        const head = colonIdx >= 0 ? val.slice(0, colonIdx) : val;
        const branch = colonIdx >= 0 ? val.slice(colonIdx + 1) : '';
        const atIdx = head.indexOf('@');
        const project = (atIdx >= 0 ? head.slice(0, atIdx) : head) || 'default';
        const source = atIdx >= 0 ? head.slice(atIdx + 1) : '';
        return { project, source: source === '*' ? '' : source, branch };
    }

    function buildContextualSearchParams(targetPath, { includeViewState = false, baseSearch = '', extraParams = {} } = {}) {
        const params = new URLSearchParams(baseSearch || '');
        // Strip auth-only params on /app/... routes
        params.delete('next');

        const { baseProject, sourceId, rawBranch } = getProjectContext();
        if (!baseSearch) {
            if (baseProject && baseProject !== 'default') {
                params.set('project', baseProject);
            } else {
                params.delete('project');
            }
            if (sourceId) {
                params.set('source', sourceId);
            } else {
                params.delete('source');
            }
            if (rawBranch && rawBranch !== '%') {
                params.set('branch', rawBranch);
            } else {
                params.delete('branch');
            }
        } else {
            if (!params.has('project') && baseProject && baseProject !== 'default') {
                params.set('project', baseProject);
            }
            if (!params.has('source') && sourceId) {
                params.set('source', sourceId);
            }
            if (!params.has('branch') && rawBranch && rawBranch !== '%') {
                params.set('branch', rawBranch);
            }
        }

        if (includeViewState) {
            if (targetPath === '/app/workspace/search') {
                const qVal = (searchQuery?.value || '').trim();
                const modeEl = document.querySelector('input[name="searchMode"]:checked');
                const modeVal = modeEl ? modeEl.value : 'rag';
                if (qVal) params.set('q', qVal);
                else params.delete('q');
                if (qVal || modeVal === 'raw') params.set('mode', modeVal);
                else params.delete('mode');
            } else {
                params.delete('q');
                if (params.get('mode') === 'rag' || params.get('mode') === 'raw') {
                    params.delete('mode');
                }
            }

            if (targetPath === '/app/graph/explorer') {
                const symVal = (cgSearchInput?.value || '').trim();
                const kindsVal = cgKindSelect ? cgKindSelect.value : 'class,function,method,file';
                const depthVal = cgRelationDepthSelect ? cgRelationDepthSelect.value : '0';
                if (symVal) params.set('symbol', symVal);
                else params.delete('symbol');
                if (kindsVal && kindsVal !== 'class,function,method,file') params.set('kinds', kindsVal);
                else params.delete('kinds');
                if (depthVal && depthVal !== '0') params.set('depth', depthVal);
                else params.delete('depth');
            } else {
                params.delete('symbol');
                params.delete('kinds');
                params.delete('depth');
            }

            if (targetPath === '/app/graph/diff') {
                const baseVal = (diffBaseProject?.value || '').trim();
                const targetVal = (diffTargetProject?.value || '').trim();
                if (baseVal) params.set('base', baseVal);
                else params.delete('base');
                if (targetVal) params.set('target', targetVal);
                else params.delete('target');
            } else {
                params.delete('base');
                params.delete('target');
            }
        }

        Object.entries(extraParams || {}).forEach(([k, v]) => {
            if (v === null || v === undefined || v === '') params.delete(k);
            else params.set(k, String(v));
        });

        return params;
    }

    function buildContextualHref(routePath, opts = {}) {
        const normPath = normalizePathname(routePath);
        if (normPath === '/login' || normPath === '/register') return normPath;
        const params = buildContextualSearchParams(normPath, opts);
        const qs = params.toString();
        return qs ? `${normPath}?${qs}` : normPath;
    }

    function updateDocumentTitleAndRouteBadge(route) {
        const activeRoute = route || getRouteByPath(activeRoutePath);
        const { baseProject } = getProjectContext();
        if (loginScreen && loginScreen.style.display !== 'none') {
            return;
        }
        document.title = `${activeRoute.title} · ${baseProject} — ProjectBrain v3.2`;
        if (activeRoutePathBadge) {
            const fullRel = window.location.pathname + window.location.search;
            activeRoutePathBadge.textContent = fullRel;
            activeRoutePathBadge.title = window.location.href;
        }
    }

    function refreshAllRouteLinks() {
        document.querySelectorAll('[data-route]').forEach(el => {
            const baseRoute = el.getAttribute('data-route');
            if (!baseRoute) return;
            el.setAttribute('href', buildContextualHref(baseRoute));
        });
        updateDocumentTitleAndRouteBadge(getRouteByPath(activeRoutePath));
    }

    function renderDomainSubnav(activeRoute) {
        if (!domainSubnavList || !activeRoute) return;
        const siblings = ROUTES.filter(r =>
            r.domainSlug === activeRoute.domainSlug &&
            (!r.hiddenFromNav || r.path === activeRoute.path) &&
            canAccessRoute(r)
        );
        domainSubnavList.innerHTML = siblings.map(r => {
            const isCurrent = r.path === activeRoute.path;
            const href = buildContextualHref(r.path);
            return `
                <li>
                    <a href="${escapeHTML(href)}" class="domain-subnav-link" data-route="${escapeHTML(r.path)}" data-route-link${isCurrent ? ' aria-current="page"' : ''}>
                        <i class="fa-solid ${escapeHTML(r.icon)}" aria-hidden="true"></i>
                        <span>${escapeHTML(r.title)}</span>
                    </a>
                </li>
            `;
        }).join('');
        if (domainSubnavBar) {
            domainSubnavBar.setAttribute('aria-label', `${activeRoute.domainLabel} routes`);
            domainSubnavBar.hidden = true;
        }
    }

    function updateBreadcrumbsForRoute(route) {
        if (!route) return;
        const domainMeta = DOMAINS[route.domainSlug] || DOMAINS.workspace;
        if (breadcrumbDomainLink) {
            breadcrumbDomainLink.textContent = route.domainLabel;
            breadcrumbDomainLink.setAttribute('data-route', domainMeta.defaultPath);
            breadcrumbDomainLink.setAttribute('href', buildContextualHref(domainMeta.defaultPath));
        }
        if (breadcrumbPageLink) {
            breadcrumbPageLink.textContent = route.title;
            breadcrumbPageLink.setAttribute('data-route', route.path);
            breadcrumbPageLink.setAttribute('href', buildContextualHref(route.path));
            breadcrumbPageLink.setAttribute('aria-current', 'page');
        }
    }

    function focusActiveRouteHeading(tabEl) {
        if (!tabEl) return;
        const heading = tabEl.querySelector('h2');
        if (!heading) return;
        if (!heading.hasAttribute('tabindex')) {
            heading.setAttribute('tabindex', '-1');
        }
        heading.focus({ preventScroll: true });
    }

    async function copyActiveRouteUrl() {
        const shareUrl = window.location.href;
        const ok = await copyTextToClipboard(shareUrl);
        if (ok) {
            if (btnCopyRouteUrl) {
                const icon = btnCopyRouteUrl.querySelector('i');
                if (icon) {
                    const prevClass = icon.className;
                    icon.className = 'fa-solid fa-check';
                    setTimeout(() => {
                        icon.className = prevClass;
                    }, 1600);
                }
            }
            showToast('Shareable route URL copied to clipboard.', 'success', 2400);
        } else {
            showToast('Failed to copy URL: clipboard unavailable or blocked.', 'error');
        }
    }

    if (btnCopyRouteUrl) {
        btnCopyRouteUrl.addEventListener('click', copyActiveRouteUrl);
    }

    function syncCurrentRouteUrl({ replace = true } = {}) {
        if (loginScreen && loginScreen.style.display !== 'none') return;
        const normPath = normalizePathname(activeRoutePath || window.location.pathname);
        if (!normPath.startsWith('/app/')) return;
        const params = buildContextualSearchParams(normPath, { includeViewState: true });
        const qs = params.toString();
        const nextUrl = qs ? `${normPath}?${qs}` : normPath;
        const currentUrl = window.location.pathname + window.location.search;
        if (nextUrl !== currentUrl) {
            if (replace) {
                window.history.replaceState({ route: normPath }, '', nextUrl);
            } else {
                window.history.pushState({ route: normPath }, '', nextUrl);
            }
        }
        refreshAllRouteLinks();
    }

    function updateSourceDropdown(baseId) {
        if (!currentSourceSelect) return;
        currentSourceSelect.innerHTML = '';

        const optAll = document.createElement('option');
        optAll.value = '';
        optAll.textContent = 'All Sources (*)';
        currentSourceSelect.appendChild(optAll);

        const optShared = document.createElement('option');
        optShared.value = '__shared__';
        optShared.textContent = 'Shared Docs Hub (__shared__)';
        currentSourceSelect.appendChild(optShared);

        const group = projectGroups[baseId] || topologyProjectsMap[baseId];
        const sources = Array.isArray(group?.sources) ? group.sources : [];
        const seen = new Set(['', '__shared__', '__default__']);

        sources.forEach(src => {
            const sid = toDisplayText(src?.source_id, '').trim();
            if (!sid || seen.has(sid)) return;
            seen.add(sid);
            const opt = document.createElement('option');
            opt.value = sid;
            const dName = toDisplayText(src?.display_name, '').trim();
            opt.textContent = dName && dName !== sid ? `${dName} (${sid})` : sid;
            currentSourceSelect.appendChild(opt);
        });

        const rawCached = localStorage.getItem(`source_${baseId}`) || '';
        const cached = rawCached === '*' ? '' : rawCached;
        if (cached && !Array.from(currentSourceSelect.options).some(o => o.value === cached)) {
            const optCached = document.createElement('option');
            optCached.value = cached;
            optCached.textContent = cached;
            currentSourceSelect.appendChild(optCached);
        }
        currentSourceSelect.value = Array.from(currentSourceSelect.options).some(o => o.value === cached) ? cached : '';
        activeSource = currentSourceSelect.value || '';
    }

    function updateBranchDropdown(baseId) {
        if (!currentBranchSelect || !branchSelectorContainer) return;
        currentBranchSelect.innerHTML = '';
        const group = projectGroups[baseId];

        if (!group || !group.branches || group.branches.size === 0) {
            branchSelectorContainer.style.display = 'none';
            const opt = document.createElement('option');
            opt.value = '';
            opt.textContent = 'Default Branch';
            currentBranchSelect.appendChild(opt);
            return;
        }

        branchSelectorContainer.style.display = 'flex';

        const optAll = document.createElement('option');
        optAll.value = '%';
        optAll.textContent = 'All Branches';
        currentBranchSelect.appendChild(optAll);

        const branchList = Array.from(group.branches).sort();
        branchList.forEach(branch => {
            const opt = document.createElement('option');
            opt.value = branch;
            opt.textContent = branch;
            currentBranchSelect.appendChild(opt);
        });

        const cached = localStorage.getItem(`branch_${baseId}`) || '%';
        if (Array.from(currentBranchSelect.options).some(o => o.value === cached)) {
            currentBranchSelect.value = cached;
        } else {
            currentBranchSelect.value = '%';
        }
    }

    function updateActiveTenantStorageHint() {
        if (!activeTenantStorageHint) return;
        const { baseProject, sourceId, rawBranch } = getProjectContext();
        const projTopo = topologyProjectsMap[baseProject];
        const dbName = toDisplayText(projTopo?.db_name, sanitizeProjectDbName(baseProject));
        const rootBranch = toDisplayText(projTopo?.root_branch, 'main');
        const textSpan = activeTenantStorageHint.querySelector('span');

        if (rawBranch === '%') {
            activeTenantStorageHint.classList.add('is-warning');
            const msg = `Target Storage: DB ${dbName} → All Branches (select a specific branch to upload)`;
            if (textSpan) textSpan.textContent = msg;
            else activeTenantStorageHint.textContent = msg;
            return;
        }

        activeTenantStorageHint.classList.remove('is-warning');
        const targetBranch = rawBranch || rootBranch;
        const branchList = Array.isArray(projTopo?.branches) ? projTopo.branches : [];
        const matchedBranch = branchList.find(b => b?.branch_name === targetBranch);
        const schemaName = toDisplayText(
            matchedBranch?.schema_name,
            sanitizeBranchSchemaName(targetBranch, rootBranch)
        );
        const sourceSuffix = sourceId ? ` · Source: ${sourceId}` : '';
        const msg = `Target Storage: DB ${dbName} → Schema ${schemaName}${sourceSuffix} (Graph + Docs)`;
        if (textSpan) textSpan.textContent = msg;
        else activeTenantStorageHint.textContent = msg;
    }

    function recalculateActiveUser({ skipHistorySync = false } = {}) {
        const allowedList = getAllowedProjectsForAccount(currentAccount);
        const fallbackProj = (allowedList && allowedList.length > 0) ? allowedList[0] : 'default';
        let selectedProj = (currentProjectSelect?.value || '').trim() || fallbackProj;
        if (allowedList && allowedList.length > 0 && !allowedList.includes(selectedProj)) {
            selectedProj = allowedList[0];
        }
        const rawSource = currentSourceSelect ? currentSourceSelect.value : activeSource;
        const cleanSource = (rawSource || '').trim();
        activeSource = cleanSource === '*' ? '' : cleanSource;
        const selectedBranch = currentBranchSelect ? currentBranchSelect.value : '';

        if (selectedProj === 'default' && !activeSource) {
            activeUser = 'default';
        } else {
            const projWithSource = activeSource ? `${selectedProj}@${activeSource}` : selectedProj;
            if (selectedBranch === '%') {
                activeUser = `${projWithSource}:%`;
            } else if (selectedBranch) {
                activeUser = `${projWithSource}:${selectedBranch}`;
            } else {
                activeUser = projWithSource;
            }
        }
        updateActiveTenantStorageHint();
        const { branch } = getProjectContext();
        if (kbBranchInput && branch) {
            kbBranchInput.value = branch;
        }
        if (docUploadScope) {
            docUploadScope.value = activeSource === '__shared__' ? 'project_shared' : 'source';
        }
        if (!skipHistorySync) {
            syncCurrentRouteUrl({ replace: true });
        } else {
            refreshAllRouteLinks();
        }
    }

    function applyQueryStateFromSearch(searchStr) {
        const params = new URLSearchParams(searchStr || '');
        const urlProj = (params.get('project') || '').trim();
        const hasUrlSource = params.has('source');
        const rawUrlSource = (params.get('source') || '').trim();
        const urlSource = rawUrlSource === '*' ? '' : rawUrlSource;
        const rawUrlBranch = (params.get('branch') || '').trim();
        const urlBranch = rawUrlBranch === 'all' ? '%' : rawUrlBranch;

        let contextChanged = false;
        if (urlProj && currentProjectSelect && isProjectAllowedForAccount(urlProj, currentAccount)) {
            if (!Array.from(currentProjectSelect.options).some(o => o.value === urlProj)) {
                const opt = document.createElement('option');
                opt.value = urlProj;
                opt.textContent = urlProj;
                currentProjectSelect.appendChild(opt);
            }
            if (currentProjectSelect.value !== urlProj) {
                currentProjectSelect.value = urlProj;
                localStorage.setItem('activeProject', urlProj);
                updateSourceDropdown(urlProj);
                updateBranchDropdown(urlProj);
                contextChanged = true;
            }
            if (urlBranch && currentBranchSelect) {
                if (!Array.from(currentBranchSelect.options).some(o => o.value === urlBranch)) {
                    if (branchSelectorContainer) branchSelectorContainer.style.display = 'flex';
                    const optB = document.createElement('option');
                    optB.value = urlBranch;
                    optB.textContent = urlBranch;
                    currentBranchSelect.appendChild(optB);
                }
                if (currentBranchSelect.value !== urlBranch) {
                    currentBranchSelect.value = urlBranch;
                    localStorage.setItem(`branch_${urlProj}`, urlBranch);
                    contextChanged = true;
                }
            }
        }

        if (hasUrlSource && currentSourceSelect) {
            const effProj = (currentProjectSelect?.value || '').trim() || 'default';
            if (urlSource && !Array.from(currentSourceSelect.options).some(o => o.value === urlSource)) {
                const optS = document.createElement('option');
                optS.value = urlSource;
                optS.textContent = urlSource;
                currentSourceSelect.appendChild(optS);
            }
            if (currentSourceSelect.value !== urlSource || activeSource !== urlSource) {
                currentSourceSelect.value = urlSource;
                activeSource = urlSource;
                localStorage.setItem(`source_${effProj}`, urlSource);
                contextChanged = true;
            }
        }

        if (contextChanged) {
            recalculateActiveUser({ skipHistorySync: true });
            if (!PBWorkbench.isPortalOnly()) {
                syncActiveProjectOnServer();
            }
            PBWorkbench.notifyContextChanged();
            if (cgProjectSelect) {
                if (activeUser !== 'default' && !Array.from(cgProjectSelect.options).some(o => o.value === activeUser)) {
                    const optCg = document.createElement('option');
                    optCg.value = activeUser;
                    optCg.textContent = activeUser;
                    cgProjectSelect.appendChild(optCg);
                }
                cgProjectSelect.value = activeUser === 'default' ? '' : activeUser;
            }
        }

        return {
            params,
            q: params.has('q') ? (params.get('q') || '') : null,
            mode: params.get('mode') || null,
            symbol: params.has('symbol') ? (params.get('symbol') || '') : null,
            kinds: params.get('kinds') || null,
            depth: params.get('depth') || null,
            base: params.get('base') || null,
            target: params.get('target') || null
        };
    }

    function resetWorkbenchScrollPosition({ blurCopilotInput = false } = {}) {
        if (blurCopilotInput && document.activeElement && typeof document.activeElement.blur === 'function') {
            if (document.activeElement.matches('#copilotPrompt, #pcopQaPrompt, #pcopDocPrompt, #pcopQcPrompt')) {
                document.activeElement.blur();
            }
        }
        try {
            window.scrollTo({ top: 0, left: 0, behavior: 'instant' });
        } catch (_) {
            window.scrollTo(0, 0);
        }
        if (document.documentElement) {
            document.documentElement.scrollTop = 0;
        }
        if (document.body) {
            document.body.scrollTop = 0;
        }
        const mainContent = document.getElementById('mainContent') || document.querySelector('.main-content');
        if (mainContent) {
            mainContent.scrollTop = 0;
            mainContent.scrollLeft = 0;
        }
    }

    function activateRoute(route, { skipTransition = false, skipFocus = false, queryContext = null, autoRunQuery = false } = {}) {
        if (!route) return;
        if (PBWorkbench.isPortalOnly() && !route.portalAllowed) {
            navigateTo(buildContextualHref('/app/portal'), { replace: true, skipTransition: true });
            return;
        }
        if (!canAccessRoute(route)) {
            showToast(route.adminOnly ? `Admin privileges required for ${route.title}.` : `Access restricted for ${route.title}.`, 'warning');
            const fallbackHome = getDefaultHomePath(currentAccount);
            const safeHome = canAccessRoute(getRouteByPath(fallbackHome)) ? fallbackHome : '/app/overview';
            navigateTo(buildContextualHref(safeHome), { replace: true, skipTransition: true });
            return;
        }

        const targetTabId = route.tabId;
        const targetContent = document.getElementById(targetTabId);
        if (!targetContent) return;

        const liveTabLinks = document.querySelectorAll('.menu-link');
        const liveTabContents = document.querySelectorAll('.tab-content');
        const prevActiveContent = Array.from(liveTabContents).find(c => c.classList.contains('active'));
        const prevTabId = prevActiveContent ? prevActiveContent.id : '';

        if (targetTabId !== 'codeGraphTab' && graphLayout?.classList.contains('is-fullscreen')) {
            setGraphFullscreen(false);
        }

        activeRoutePath = route.path;

        const runDomSwitch = () => {
            liveTabLinks.forEach(link => {
                const isMatch = link.getAttribute('data-tab') === targetTabId;
                link.classList.toggle('active', isMatch);
                if (isMatch) {
                    link.setAttribute('aria-current', 'page');
                } else {
                    link.removeAttribute('aria-current');
                }
            });
            expandMoreNavIfContainsActive();
            liveTabContents.forEach(content => {
                content.classList.toggle('active', content === targetContent);
            });
            if (gesContextBar) {
                gesContextBar.hidden = PBWorkbench.isPortalOnly() || !CONTEXT_BAR_TAB_IDS.has(targetTabId);
            }
            updateBreadcrumbsForRoute(route);
            renderDomainSubnav(route);
            refreshAllRouteLinks();
            resetWorkbenchScrollPosition({ blurCopilotInput: skipFocus });
        };

        const involvesCodeGraph = targetTabId === 'codeGraphTab' || prevTabId === 'codeGraphTab';
        const canAnimateTransition = (
            !skipTransition &&
            !involvesCodeGraph &&
            prevTabId !== targetTabId &&
            typeof document.startViewTransition === 'function' &&
            !window.matchMedia('(prefers-reduced-motion: reduce)').matches &&
            !hasOpenModalDialog()
        );

        if (canAnimateTransition) {
            const vt = document.startViewTransition(runDomSwitch);
            vt.finished.finally(() => {
                if (!skipFocus) focusActiveRouteHeading(targetContent);
                resetWorkbenchScrollPosition({ blurCopilotInput: skipFocus });
            });
        } else {
            runDomSwitch();
            if (!skipFocus) focusActiveRouteHeading(targetContent);
            requestAnimationFrame(() => resetWorkbenchScrollPosition({ blurCopilotInput: skipFocus }));
        }

        // Trigger data loaders and apply view-specific query parameters
        if (targetTabId === 'dashboardTab') {
            renderGesHomePanel();
            loadGesHomeSummary();
            loadStats();
            if (userRole === 'admin') {
                loadPluginSummary();
            }
            loadHardwareStatus();
        } else if (targetTabId === 'copilotTab') {
            ensureCopilotPolishObserver();
        } else if (targetTabId === 'projectRegistryTab') {
            loadProjectsList();
        } else if (targetTabId === 'sourcesHubTab') {
            loadSourcesHub();
        } else if (targetTabId === 'codeGraphTab') {
            if (cgProjectSelect) {
                const desiredCg = activeUser === 'default' ? '' : activeUser;
                if (desiredCg && !Array.from(cgProjectSelect.options).some(o => o.value === desiredCg)) {
                    const opt = document.createElement('option');
                    opt.value = desiredCg;
                    opt.textContent = desiredCg;
                    cgProjectSelect.appendChild(opt);
                }
                cgProjectSelect.value = desiredCg;
            }
            if (queryContext) {
                if (queryContext.symbol !== null && cgSearchInput) {
                    cgSearchInput.value = queryContext.symbol;
                }
                if (queryContext.kinds && cgKindSelect) {
                    if (!Array.from(cgKindSelect.options).some(o => o.value === queryContext.kinds)) {
                        const optK = document.createElement('option');
                        optK.value = queryContext.kinds;
                        optK.textContent = queryContext.kinds;
                        cgKindSelect.appendChild(optK);
                    }
                    cgKindSelect.value = queryContext.kinds;
                }
                if (queryContext.depth !== null && cgRelationDepthSelect) {
                    if (Array.from(cgRelationDepthSelect.options).some(o => o.value === queryContext.depth)) {
                        cgRelationDepthSelect.value = queryContext.depth;
                    }
                }
            }
            ensureGraphBuilderLoaded({ refreshHistory: true });
            setTimeout(() => loadCodeGraph({ skipUrlSync: true }), 40);
        } else if (targetTabId === 'compareTab') {
            if (queryContext) {
                if (queryContext.base && diffBaseProject) {
                    if (!Array.from(diffBaseProject.options).some(o => o.value === queryContext.base)) {
                        const optB = document.createElement('option');
                        optB.value = queryContext.base;
                        optB.textContent = queryContext.base;
                        diffBaseProject.appendChild(optB);
                    }
                    diffBaseProject.value = queryContext.base;
                }
                if (queryContext.target && diffTargetProject) {
                    if (!Array.from(diffTargetProject.options).some(o => o.value === queryContext.target)) {
                        const optT = document.createElement('option');
                        optT.value = queryContext.target;
                        optT.textContent = queryContext.target;
                        diffTargetProject.appendChild(optT);
                    }
                    diffTargetProject.value = queryContext.target;
                }
                if (autoRunQuery && queryContext.base && queryContext.target) {
                    compareVersions({ skipUrlSync: true });
                }
            }
        } else if (targetTabId === 'kbTab') {
            loadKbLayout();
            loadKbBuildJobs();
            loadKbCoverage();
        } else if (targetTabId === 'profileTab') {
            loadProfileView();
        }

        // Lazy-load optional v3.1 ES module and invoke registered tab activation hooks
        activateModularTab(route, targetContent, queryContext);
    }

    function getSafeRedirectFallback() {
        const candidate = getDefaultHomePath(currentAccount);
        if (candidate && candidate !== '/app/settings/ai' && canAccessRoute(getRouteByPath(candidate))) {
            return candidate;
        }
        return '/app/overview';
    }

    function resolveRetiredRouteRedirect(normPath) {
        if (PBWorkbench.isPortalOnly()) return null;
        const isEn = isEnglishLocale();
        const pickSafeTarget = (preferredPath) => (
            canAccessRoute(getRouteByPath(preferredPath)) ? preferredPath : getSafeRedirectFallback()
        );
        if (normPath === '/app/platform/mcp') {
            return {
                targetPath: pickSafeTarget('/app/onboarding'),
                toastMessage: isEn
                    ? 'Legacy MCP Clients moved to Onboarding & CodeVista Kit.'
                    : 'MCP Clients (cũ) đã chuyển sang Kết nối CodeVista.'
            };
        }
        if (normPath === '/app/settings/ai') {
            const isAdmin = userRole === 'admin';
            return {
                targetPath: isAdmin ? '/app/admin/gateway' : getSafeRedirectFallback(),
                toastMessage: isAdmin
                    ? (isEn ? 'AI & LLM Settings moved to AI Gateway Console.' : 'Cài đặt AI (cũ) đã gộp vào AI Gateway Console.')
                    : (isEn ? 'AI & LLM Settings are managed by administrators in AI Gateway Console.' : 'Cài đặt AI (cũ) chỉ dành cho quản trị viên tại AI Gateway Console.')
            };
        }
        if (normPath === '/app/platform/plugins') {
            return {
                targetPath: pickSafeTarget('/app/overview'),
                toastMessage: isEn
                    ? 'Plugins & Hardware is retired; redirected to Overview.'
                    : 'Plugins & Phần cứng đã được rút gọn; đã chuyển về Tổng quan.'
            };
        }
        if (normPath === '/app/workspace/memories') {
            return {
                targetPath: pickSafeTarget('/app/docs'),
                toastMessage: isEn
                    ? 'Legacy Memories moved to Knowledge Hub (Docs).'
                    : 'Memories (cũ) đã chuyển sang Kho Tri thức (Docs).'
            };
        }
        if (normPath === '/app/workspace/search') {
            return {
                targetPath: pickSafeTarget('/app/copilot'),
                toastMessage: isEn
                    ? 'Legacy Search moved to AI Copilot.'
                    : 'Tìm kiếm (cũ) đã gộp vào Hỏi đáp AI (Copilot).'
            };
        }
        if (normPath === '/app/platform/qa') {
            return {
                targetPath: pickSafeTarget('/app/qa/workbench'),
                toastMessage: isEn
                    ? 'Legacy QA Layer 1 moved to QC Workbench.'
                    : 'QA Layer 1 (cũ) đã chuyển sang QC Workbench.'
            };
        }
        return null;
    }

    function notifyLegacyIamRedirect() {
        showToast(
            isEnglishLocale()
                ? 'Identity RBAC is now unified under Team & Members.'
                : 'Đã gộp Identity RBAC vào Đội ngũ & Phân quyền.',
            'info',
            3600
        );
    }

    function navigateTo(rawUrl, { replace = false, skipTransition = false, skipFocus = false, autoRunQuery = true } = {}) {
        let parsed;
        try {
            parsed = new URL(rawUrl || '/app/overview', window.location.origin);
        } catch (_) {
            parsed = new URL('/app/overview', window.location.origin);
        }

        const guardedPathname = enforcePortalRouteGuard(parsed.pathname);
        const normPath = normalizePathname(guardedPathname);
        if (normPath === '/app/settings/iam' && !PBWorkbench.isPortalOnly()) {
            notifyLegacyIamRedirect();
            navigateTo(`/app/pm/team${parsed.search || ''}`, { replace: true, skipTransition, skipFocus, autoRunQuery });
            return;
        }
        const retiredRedirect = resolveRetiredRouteRedirect(normPath);
        if (retiredRedirect) {
            showToast(retiredRedirect.toastMessage, 'info', 3600);
            navigateTo(`${retiredRedirect.targetPath}${parsed.search || ''}`, { replace: true, skipTransition, skipFocus, autoRunQuery });
            return;
        }
        if (normPath === '/login' || normPath === '/register') {
            const nextFull = normPath + parsed.search;
            if (nextFull !== window.location.pathname + window.location.search) {
                if (replace) window.history.replaceState({ auth: true }, '', nextFull);
                else window.history.pushState({ auth: true }, '', nextFull);
            }
            showLoginGate({ preserveAuthUrl: true });
            return;
        }

        let route = getRouteByPath(normPath);
        if (PBWorkbench.isPortalOnly() && !route.portalAllowed) {
            route = getRouteByPath('/app/portal');
        }
        if (!canAccessRoute(route)) {
            showToast(route.adminOnly ? `Admin privileges required for ${route.title}.` : `Access restricted for ${route.title}.`, 'warning');
            if (currentAccount) {
                const fallbackHome = getDefaultHomePath(currentAccount);
                const safeHome = canAccessRoute(getRouteByPath(fallbackHome)) ? fallbackHome : '/app/overview';
                const safeRoute = getRouteByPath(safeHome);
                if (canAccessRoute(safeRoute)) {
                    const safeUrl = buildContextualHref(safeRoute.path);
                    if (safeUrl !== window.location.pathname + window.location.search) {
                        window.history.replaceState({ route: safeRoute.path }, '', safeUrl);
                    }
                    activateRoute(safeRoute, { skipTransition, skipFocus, queryContext: null, autoRunQuery: false });
                }
            }
            return;
        }

        const queryContext = applyQueryStateFromSearch(parsed.search);
        const mergedParams = buildContextualSearchParams(route.path, { baseSearch: parsed.search });
        const qs = mergedParams.toString();
        const canonicalUrl = qs ? `${route.path}?${qs}` : route.path;
        const currentUrl = window.location.pathname + window.location.search;

        if (canonicalUrl !== currentUrl) {
            if (replace) {
                window.history.replaceState({ route: route.path }, '', canonicalUrl);
            } else {
                window.history.pushState({ route: route.path }, '', canonicalUrl);
            }
        }

        activateRoute(route, { skipTransition, skipFocus, queryContext, autoRunQuery });
    }

    async function applyRouteFromLocation({ replaceHistory = true, skipTransition = false, skipFocus = false, autoRunQuery = true } = {}) {
        const rawPath = window.location.pathname;
        const rawSearch = window.location.search;
        const normPath = normalizePathname(rawPath);

        if (normPath === '/login' || normPath === '/register') {
            showLoginGate({ preserveAuthUrl: true });
            return;
        }

        if (!currentAccount) {
            showLoginGate({ preserveAuthUrl: false });
            return;
        }

        const cleanRawPath = String(rawPath || '/').trim().replace(/\/+$/, '') || '/';
        const isBareRoot = cleanRawPath === '/' || cleanRawPath === '/app';
        const isLegacyIamRedirect = !PBWorkbench.isPortalOnly() && normPath === '/app/settings/iam';
        const retiredRedirect = isLegacyIamRedirect ? null : resolveRetiredRouteRedirect(normPath);
        const effectiveReplaceHistory = replaceHistory || isLegacyIamRedirect || Boolean(retiredRedirect);
        let route = getRouteByPath(
            isBareRoot
                ? getDefaultHomePath(currentAccount)
                : (isLegacyIamRedirect
                    ? '/app/pm/team'
                    : (retiredRedirect ? retiredRedirect.targetPath : enforcePortalRouteGuard(normPath)))
        );
        if (isLegacyIamRedirect) {
            notifyLegacyIamRedirect();
        } else if (retiredRedirect) {
            showToast(retiredRedirect.toastMessage, 'info', 3600);
        }
        let redirectedFromUnauthorized = false;
        if (PBWorkbench.isPortalOnly() && !route.portalAllowed) {
            route = getRouteByPath('/app/portal');
            redirectedFromUnauthorized = true;
        } else if (!canAccessRoute(route)) {
            showToast(route.adminOnly ? `Admin privileges required for ${route.title}.` : `Access restricted for ${route.title}.`, 'warning');
            const fallbackHome = getDefaultHomePath(currentAccount);
            route = getRouteByPath(canAccessRoute(getRouteByPath(fallbackHome)) ? fallbackHome : '/app/overview');
            redirectedFromUnauthorized = true;
        }

        const queryContext = applyQueryStateFromSearch(rawSearch);
        const mergedParams = buildContextualSearchParams(route.path, {
            baseSearch: redirectedFromUnauthorized ? '' : rawSearch
        });
        const qs = mergedParams.toString();
        const canonicalUrl = qs ? `${route.path}?${qs}` : route.path;

        if (effectiveReplaceHistory && canonicalUrl !== rawPath + rawSearch) {
            window.history.replaceState({ route: route.path }, '', canonicalUrl);
        }

        if (loginScreen && loginScreen.style.display !== 'none') {
            loginScreen.style.display = 'none';
            setAppShellInert(false);
            if (dashboardContainer) dashboardContainer.style.display = 'grid';
            if (userProfileWidget) userProfileWidget.style.display = 'flex';
        }

        activateRoute(route, { skipTransition, skipFocus, queryContext, autoRunQuery });
        resetWorkbenchScrollPosition({ blurCopilotInput: skipFocus });
        requestAnimationFrame(() => resetWorkbenchScrollPosition({ blurCopilotInput: skipFocus }));
    }

    function switchTab(targetTabId, opts = {}) {
        if (!targetTabId) return;
        const route = getRouteByTabId(targetTabId);
        navigateTo(buildContextualHref(route.path), opts);
        resetWorkbenchScrollPosition({ blurCopilotInput: Boolean(opts && opts.skipFocus) });
    }

    // Intercept normal left-clicks on internal route links while preserving Cmd/Ctrl/Middle/Right-click Open in New Tab
    document.addEventListener('click', (e) => {
        if (e.defaultPrevented) return;
        if (e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
        const anchor = e.target.closest('a[href]');
        if (!anchor) return;
        if (anchor.target && anchor.target !== '_self') return;
        if (anchor.hasAttribute('download')) return;

        const rawHref = anchor.getAttribute('href') || '';
        if (!rawHref.startsWith('/') || rawHref.startsWith('//')) return;

        let url;
        try {
            url = new URL(rawHref, window.location.origin);
        } catch (_) {
            return;
        }
        const normPath = normalizePathname(url.pathname);
        if (normPath.startsWith('/app/') || normPath === '/login' || normPath === '/register') {
            e.preventDefault();
            if (aiSettingsDialog?.open && anchor.id === 'btnOpenFullAiPage') {
                aiSettingsDialog.close('navigate');
            }
            navigateTo(url.pathname + url.search);
        }
    });

    if ('scrollRestoration' in window.history) {
        try {
            window.history.scrollRestoration = 'manual';
        } catch (_) {
            // ignore
        }
    }

    window.addEventListener('popstate', () => {
        applyRouteFromLocation({
            replaceHistory: false,
            skipTransition: false,
            skipFocus: false,
            autoRunQuery: true
        });
    });

    function setupTabsAndSidebar() {
        document.querySelectorAll('[data-tab-jump]').forEach(btn => {
            if (btn.tagName === 'A') return;
            btn.addEventListener('click', () => {
                const targetTab = btn.getAttribute('data-tab-jump');
                switchTab(targetTab);
            });
        });

        if (btnToggleSidebar && dashboardContainer) {
            const savedCollapsed = localStorage.getItem('pb-sidebar-collapsed') === 'true';
            if (savedCollapsed) {
                dashboardContainer.classList.add('sidebar-collapsed');
                btnToggleSidebar.setAttribute('aria-expanded', 'false');
            }
            btnToggleSidebar.addEventListener('click', () => {
                const collapsed = dashboardContainer.classList.toggle('sidebar-collapsed');
                btnToggleSidebar.setAttribute('aria-expanded', collapsed ? 'false' : 'true');
                localStorage.setItem('pb-sidebar-collapsed', collapsed ? 'true' : 'false');
            });
        }

        // Global Locale Switcher ([VI | EN])
        if (globalLocaleSwitch) {
            globalLocaleSwitch.addEventListener('click', (e) => {
                const btn = e.target.closest('[data-set-locale]');
                if (!btn) return;
                const nextLang = String(btn.getAttribute('data-set-locale') || 'vi').trim().toLowerCase();
                setLocale(nextLang);
            });
        }

        // Avatar dropdown menu (Role preview, Profile, Help Guide, Logout)
        if (gesAvatarMenuBtn && gesAvatarMenu) {
            gesAvatarMenuBtn.addEventListener('click', (e) => {
                e.stopPropagation();
                avatarMenuOpen = !avatarMenuOpen;
                gesAvatarMenu.hidden = !avatarMenuOpen;
                gesAvatarMenuBtn.setAttribute('aria-expanded', avatarMenuOpen ? 'true' : 'false');
            });

            gesAvatarMenu.addEventListener('click', (e) => {
                const closeTrigger = e.target.closest('a, #btnOpenHelpGuide, #btnLogout');
                if (closeTrigger) {
                    closeAvatarMenu();
                }
            });

            document.addEventListener('click', (e) => {
                if (!avatarMenuOpen) return;
                if (userProfileWidget && !userProfileWidget.contains(e.target)) {
                    closeAvatarMenu();
                }
            });

            document.addEventListener('keydown', (e) => {
                if (e.key === 'Escape' && avatarMenuOpen) {
                    e.preventDefault();
                    closeAvatarMenu({ restoreFocus: true });
                }
            });
        }

        window.addEventListener('pb:locale-changed', () => {
            applyLoginRecoveryLocale();
            if (currentAccount) {
                updateAvatarIdentity(currentAccount);
                updateGesSeedTokenBanner(currentAccount);
                renderGesHomePanel();
            }
            applyCopilotCompactPolish();
        });
        window.addEventListener('pb:persona-preview-changed', () => {
            if (currentAccount) {
                updateAvatarIdentity(currentAccount);
                renderGesHomePanel();
            }
        });
    }

    // =========================================================================
    // 10. Topbar Live AI Gateway Health Indicator & Workbench Initialization
    // =========================================================================
    const GATEWAY_HEALTH_POLL_MS = 30000;
    const GATEWAY_HEALTH_STATE_CLASSES = [
        'is-online',
        'is-degraded',
        'is-offline',
        'is-unconfigured',
        'is-checking'
    ];
    let gatewayHealthPollTimer = null;
    let gatewayHealthInFlight = null;
    let lastGatewayHealthData = null;
    let gatewayHealthLifecycleBound = false;

    function isAdminUserForGateway() {
        return userRole === 'admin'
            || document.documentElement.getAttribute('data-pb-role') === 'admin'
            || window.__PB_CURRENT_USER__?.role === 'admin';
    }

    function applyTopbarGatewayHealthState(data, { checking = false } = {}) {
        if (!gesGatewayHealthPill) return;

        let visualState = 'offline';
        if (checking) {
            visualState = 'checking';
        } else {
            const rawStatus = String(data?.status || 'offline').trim().toLowerCase();
            if (rawStatus === 'unconfigured') {
                visualState = 'unconfigured';
            } else if (rawStatus === 'offline') {
                visualState = 'offline';
            } else if (rawStatus === 'degraded' || Boolean(data?.failover_active)) {
                visualState = 'degraded';
            } else if (rawStatus === 'online') {
                visualState = 'online';
            } else {
                visualState = 'offline';
            }
        }

        GATEWAY_HEALTH_STATE_CLASSES.forEach(cls => gesGatewayHealthPill.classList.remove(cls));
        gesGatewayHealthPill.classList.add(`is-${visualState}`);

        let labelText = 'AI Gateway';
        if (visualState === 'online') {
            labelText = data?.active_model_name || data?.active_alias || 'Gateway';
        } else if (visualState === 'degraded') {
            const target = data?.active_upstream_name || data?.active_model_name || data?.active_alias || 'Degraded';
            labelText = `Failover: ${target}`;
        } else if (visualState === 'offline') {
            labelText = 'AI Offline';
        } else if (visualState === 'unconfigured') {
            labelText = 'No AI';
        }

        if (gesGatewayHealthLabel) {
            gesGatewayHealthLabel.textContent = labelText;
        }

        if (checking) {
            gesGatewayHealthPill.title = 'Status: checking · AI Gateway';
            gesGatewayHealthPill.setAttribute('aria-label', 'AI Gateway Status: checking');
            return;
        }

        const tooltipParts = [`Status: ${visualState}`];
        if (data?.active_alias) {
            tooltipParts.push(`Alias: ${data.active_alias}`);
        }
        if (data?.active_upstream_name) {
            const upstreamDesc = data?.active_model_name
                ? `${data.active_upstream_name} (${data.active_model_name})`
                : data.active_upstream_name;
            tooltipParts.push(`Upstream: ${upstreamDesc}`);
        }
        if (data?.active_model_name) {
            tooltipParts.push(`Model: ${data.active_model_name}`);
        }
        if (data && (data.healthy_upstreams !== undefined || data.total_upstreams !== undefined)) {
            const healthyCount = Number(data.healthy_upstreams || 0);
            const totalCount = Number(data.total_upstreams || 0);
            tooltipParts.push(`Healthy: ${healthyCount}/${totalCount}`);
        }
        if (data?.failover_active) {
            tooltipParts.push('Failover: active');
        }
        const tooltip = tooltipParts.join(' · ');
        gesGatewayHealthPill.title = tooltip;
        gesGatewayHealthPill.setAttribute('aria-label', `AI Gateway Status — ${tooltip}`);
    }

    function stopTopbarGatewayHealthPolling() {
        if (gatewayHealthPollTimer !== null) {
            window.clearInterval(gatewayHealthPollTimer);
            gatewayHealthPollTimer = null;
        }
    }

    async function refreshTopbarGatewayHealth({ showChecking = false } = {}) {
        if (!gesGatewayHealthPill) return null;
        if (PBWorkbench.isPortalOnly()) {
            gesGatewayHealthPill.hidden = true;
            stopTopbarGatewayHealthPolling();
            return null;
        }
        gesGatewayHealthPill.hidden = false;

        if (gatewayHealthInFlight) {
            return gatewayHealthInFlight;
        }

        if (showChecking && !lastGatewayHealthData) {
            applyTopbarGatewayHealthState(null, { checking: true });
        }

        gatewayHealthInFlight = (async () => {
            try {
                const res = await fetch('/health/gateway', {
                    method: 'GET',
                    cache: 'no-store',
                    headers: { Accept: 'application/json' }
                });
                if (!res.ok) {
                    const fallback = {
                        status: 'offline',
                        active_alias: null,
                        active_upstream_name: null,
                        active_model_name: null,
                        healthy_upstreams: 0,
                        total_upstreams: 0,
                        failover_active: false
                    };
                    lastGatewayHealthData = fallback;
                    applyTopbarGatewayHealthState(fallback);
                    return fallback;
                }
                const payload = await res.json();
                lastGatewayHealthData = payload;
                applyTopbarGatewayHealthState(payload);
                return payload;
            } catch (_) {
                const fallback = {
                    status: 'offline',
                    active_alias: null,
                    active_upstream_name: null,
                    active_model_name: null,
                    healthy_upstreams: 0,
                    total_upstreams: 0,
                    failover_active: false
                };
                lastGatewayHealthData = fallback;
                applyTopbarGatewayHealthState(fallback);
                return fallback;
            } finally {
                gatewayHealthInFlight = null;
            }
        })();

        return gatewayHealthInFlight;
    }

    function bindGatewayHealthLifecycleListeners() {
        if (gatewayHealthLifecycleBound) return;
        gatewayHealthLifecycleBound = true;

        document.addEventListener('visibilitychange', () => {
            if (document.hidden) {
                stopTopbarGatewayHealthPolling();
            } else if (isInitialized && currentAccount && !PBWorkbench.isPortalOnly()) {
                startTopbarGatewayHealthPolling({ immediate: true });
            }
        });

        window.addEventListener('pagehide', () => {
            stopTopbarGatewayHealthPolling();
        });
    }

    function startTopbarGatewayHealthPolling({ immediate = true } = {}) {
        stopTopbarGatewayHealthPolling();
        if (!gesGatewayHealthPill) return;
        if (PBWorkbench.isPortalOnly()) {
            gesGatewayHealthPill.hidden = true;
            return;
        }
        gesGatewayHealthPill.hidden = false;
        bindGatewayHealthLifecycleListeners();

        if (document.hidden) return;
        if (immediate) {
            refreshTopbarGatewayHealth({ showChecking: !lastGatewayHealthData });
        }
        gatewayHealthPollTimer = window.setInterval(() => {
            if (!document.hidden && currentAccount && !PBWorkbench.isPortalOnly()) {
                refreshTopbarGatewayHealth();
            }
        }, GATEWAY_HEALTH_POLL_MS);
    }

    async function initWorkbench() {
        if (!listenersBound) {
            listenersBound = true;
            setupTabsAndSidebar();
            bindWorkbenchListeners();
        }

        await loadProjects();
        await applyRouteFromLocation({
            replaceHistory: true,
            skipTransition: true,
            skipFocus: true,
            autoRunQuery: true
        });

        if (!PBWorkbench.isPortalOnly()) {
            loadStats();
            loadMemories();
            loadIngestedDocuments();
            loadHardwareStatus();
            if (userRole === 'admin') {
                loadPluginSummary();
                loadAiSettings({ probeOllama: false });
            }

            syncActiveProjectOnServer();
            startTopbarGatewayHealthPolling({ immediate: true });
        } else {
            stopTopbarGatewayHealthPolling();
            if (gesGatewayHealthPill) gesGatewayHealthPill.hidden = true;
        }
    }

    function syncActiveProjectOnServer() {
        fetch('/memory/active-project', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ project_id: activeUser })
        }).catch(err => console.error('Failed to sync active project:', err));
    }

    function onWorkspaceContextChanged() {
        applyRoleRestrictions();
        syncCurrentRouteUrl({ replace: true });
        PBWorkbench.notifyContextChanged();
        if (PBWorkbench.isPortalOnly()) {
            stopTopbarGatewayHealthPolling();
            if (gesGatewayHealthPill) gesGatewayHealthPill.hidden = true;
            return;
        }
        syncActiveProjectOnServer();
        refreshTopbarGatewayHealth();
        loadStats();
        renderGesHomePanel();
        loadGesHomeSummary();
        loadMemories();
        loadIngestedDocuments();
        if (userRole === 'admin') {
            loadPluginSummary();
        }

        if (cgProjectSelect) {
            cgProjectSelect.value = activeUser === 'default' ? '' : activeUser;
        }
        const cgTab = document.getElementById('codeGraphTab');
        if (cgTab && cgTab.classList.contains('active')) {
            loadCodeGraph({ skipUrlSync: true });
            ensureGraphBuilderLoaded({ refreshHistory: true });
        }
        stopKbBuildJobPolling({ clearJobs: true });
        loadKbLayout();
        loadKbBuildJobs();
        const kbTab = document.getElementById('kbTab');
        if (kbTab && kbTab.classList.contains('active')) {
            loadKbCoverage();
        }
        const sourcesTab = document.getElementById('sourcesHubTab');
        if (sourcesTab && sourcesTab.classList.contains('active')) {
            loadSourcesHub();
        }
    }

    function bindWorkbenchListeners() {
        if (currentUser) {
            currentUser.value = localStorage.getItem('currentUser') || currentAccount?.username || '';
            currentUser.addEventListener('input', () => {
                localStorage.setItem('currentUser', currentUser.value.trim());
            });
        }

        if (currentProjectSelect) {
            currentProjectSelect.addEventListener('change', (e) => {
                const selectedProj = e.target.value.trim() || 'default';
                localStorage.setItem('activeProject', selectedProj);
                updateSourceDropdown(selectedProj);
                updateBranchDropdown(selectedProj);
                recalculateActiveUser({ skipHistorySync: true });
                onWorkspaceContextChanged();
            });
        }

        if (currentSourceSelect) {
            currentSourceSelect.addEventListener('change', () => {
                const selectedProj = (currentProjectSelect?.value || '').trim() || 'default';
                const val = currentSourceSelect.value.trim();
                activeSource = val === '*' ? '' : val;
                localStorage.setItem(`source_${selectedProj}`, activeSource);
                recalculateActiveUser({ skipHistorySync: true });
                onWorkspaceContextChanged();
            });
        }

        if (currentBranchSelect) {
            currentBranchSelect.addEventListener('change', () => {
                const selectedProj = (currentProjectSelect?.value || '').trim() || 'default';
                localStorage.setItem(`branch_${selectedProj}`, currentBranchSelect.value);
                recalculateActiveUser({ skipHistorySync: true });
                onWorkspaceContextChanged();
            });
        }

        if (btnCompareVersions) btnCompareVersions.addEventListener('click', () => compareVersions());
        if (gesGatewayHealthPill) {
            gesGatewayHealthPill.addEventListener('click', async () => {
                if (isAdminUserForGateway()) {
                    navigateTo(buildContextualHref('/app/admin/gateway'));
                    return;
                }
                const data = await refreshTopbarGatewayHealth({ showChecking: false });
                const summary = gesGatewayHealthPill.title || 'AI Gateway status refreshed.';
                const rawStatus = String(data?.status || 'offline').trim().toLowerCase();
                let toastType = 'error';
                if (rawStatus === 'online' && !data?.failover_active) {
                    toastType = 'success';
                } else if (rawStatus === 'degraded' || data?.failover_active) {
                    toastType = 'warning';
                } else if (rawStatus === 'unconfigured') {
                    toastType = 'info';
                }
                PBWorkbench.showToast(`AI Gateway · ${summary}`, toastType, 4000);
            });
        }
        if (diffBaseProject) diffBaseProject.addEventListener('change', () => syncCurrentRouteUrl({ replace: true }));
        if (diffTargetProject) diffTargetProject.addEventListener('change', () => syncCurrentRouteUrl({ replace: true }));
        if (btnSaveMemory) btnSaveMemory.addEventListener('click', saveMemory);
        if (btnUploadDoc) btnUploadDoc.addEventListener('click', uploadDocument);
        if (docUploadFile) docUploadFile.addEventListener('change', handleFileSelect);
        if (btnRefreshDocs) btnRefreshDocs.addEventListener('click', loadIngestedDocuments);
        if (memoryFilterInput) memoryFilterInput.addEventListener('input', renderFilteredMemories);

        if (uploadDropzone && docUploadFile) {
            uploadDropzone.addEventListener('dragover', (e) => {
                e.preventDefault();
                uploadDropzone.style.borderColor = 'var(--brand)';
                uploadDropzone.style.background = 'var(--brand-tint)';
            });
            uploadDropzone.addEventListener('dragleave', () => {
                uploadDropzone.style.borderColor = '';
                uploadDropzone.style.background = '';
            });
            uploadDropzone.addEventListener('drop', (e) => {
                e.preventDefault();
                uploadDropzone.style.borderColor = '';
                uploadDropzone.style.background = '';
                if (e.dataTransfer.files.length > 0) {
                    docUploadFile.files = e.dataTransfer.files;
                    handleFileSelect();
                }
            });
        }

        if (btnRefreshHistory) btnRefreshHistory.addEventListener('click', () => {
            loadMemories();
            loadIngestedDocuments();
        });
        if (btnSearch) btnSearch.addEventListener('click', () => performSearch());
        document.querySelectorAll('input[name="searchMode"]').forEach(radio => {
            radio.addEventListener('change', () => syncCurrentRouteUrl({ replace: true }));
        });
        if (btnGenerateDoc) btnGenerateDoc.addEventListener('click', generateDoc);
        if (btnCopyDoc) btnCopyDoc.addEventListener('click', copyDocToClipboard);
        if (btnDeleteAll) btnDeleteAll.addEventListener('click', deleteAllMemories);

        // AI Settings Dialog Listeners (legacy #aiSettingsTab removed)
        if (btnRefreshAiProbe) btnRefreshAiProbe.addEventListener('click', () => loadAiSettings({ probeOllama: true }));
        if (btnTestAiSettings) btnTestAiSettings.addEventListener('click', () => testAiSettingsConnection('ai'));
        if (aiSettingsDialog) {
            const closeBtns = aiSettingsDialog.querySelectorAll('[command="close"][commandfor="aiSettingsDialog"]');
            closeBtns.forEach(btn => {
                btn.addEventListener('click', () => {
                    if (aiSettingsDialog.open) aiSettingsDialog.close('cancel');
                });
            });
            if (btnCancelAiSettings) {
                btnCancelAiSettings.addEventListener('click', () => {
                    if (aiSettingsDialog.open) aiSettingsDialog.close('cancel');
                });
            }
        }
        document.addEventListener('click', (e) => {
            const trigger = e.target.closest('[data-open-ai-settings="true"]');
            if (trigger) {
                if (userRole === 'admin') {
                    navigateTo(buildContextualHref('/app/admin/gateway'));
                } else {
                    showToast(
                        isEnglishLocale()
                            ? 'AI & LLM settings are managed by administrators in AI Gateway Console.'
                            : 'Cài đặt AI & LLM do quản trị viên quản lý tại AI Gateway Console.',
                        'info',
                        3600
                    );
                    navigateTo(buildContextualHref(getSafeRedirectFallback()));
                }
            }
        });

        if (searchQuery) {
            searchQuery.addEventListener('keydown', (e) => {
                if (e.key === 'Enter') performSearch();
            });
        }
        if (copilotPrompt) {
            copilotPrompt.addEventListener('keydown', (e) => {
                if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) generateDoc();
            });
        }

        // Dead legacy #mcpTab listeners removed (MCP setup unified under /app/onboarding)

        // CodeGraph Listeners
        if (btnLoadCodeGraph) btnLoadCodeGraph.addEventListener('click', () => loadCodeGraph());
        if (cgKindSelect) cgKindSelect.addEventListener('change', () => loadCodeGraph());
        if (cgRelationDepthSelect) cgRelationDepthSelect.addEventListener('change', () => loadCodeGraph());
        if (btnGraphZoomIn) {
            btnGraphZoomIn.addEventListener('click', () => {
                if (!cgNetwork) return;
                cgNetwork.moveTo({
                    scale: cgNetwork.getScale() * 1.25,
                    animation: false
                });
            });
        }
        if (btnGraphZoomOut) {
            btnGraphZoomOut.addEventListener('click', () => {
                if (!cgNetwork) return;
                cgNetwork.moveTo({
                    scale: cgNetwork.getScale() * 0.8,
                    animation: false
                });
            });
        }
        if (btnGraphFit) {
            btnGraphFit.addEventListener('click', resizeAndFitCodeGraph);
        }
        if (btnGraphPhysics) {
            btnGraphPhysics.addEventListener('click', () => {
                cgPhysicsEnabled = !cgPhysicsEnabled;
                syncGraphPhysicsButton();
                if (cgNetwork) {
                    cgNetwork.setOptions({ physics: { enabled: cgPhysicsEnabled } });
                }
            });
        }
        if (btnGraphFullscreen) {
            btnGraphFullscreen.addEventListener('click', toggleGraphFullscreen);
        }
        if (btnCloseNodeDetails && nodeDetailsPanel) {
            btnCloseNodeDetails.addEventListener('click', () => {
                nodeDetailsPanel.style.display = 'none';
                if (cgNetwork) cgNetwork.unselectAll();
            });
        }
        if (cgSearchInput) {
            cgSearchInput.addEventListener('keydown', (e) => {
                if (e.key === 'Enter') loadCodeGraph();
            });
        }
        if (cgProjectSelect) {
            cgProjectSelect.addEventListener('change', (e) => {
                const val = e.target.value.trim();
                activeUser = val || 'default';
                if (currentProjectSelect) {
                    const parsed = parseProjectSourceBranch(val);
                    const base = parsed.project || 'default';
                    const src = parsed.source || '';
                    const br = parsed.branch || '';
                    if (Array.from(currentProjectSelect.options).some(o => o.value === base)) {
                        currentProjectSelect.value = base;
                        localStorage.setItem('activeProject', base);
                        updateSourceDropdown(base);
                        if (currentSourceSelect) {
                            if (src && !Array.from(currentSourceSelect.options).some(o => o.value === src)) {
                                const optS = document.createElement('option');
                                optS.value = src;
                                optS.textContent = src;
                                currentSourceSelect.appendChild(optS);
                            }
                            currentSourceSelect.value = src;
                            activeSource = src;
                            localStorage.setItem(`source_${base}`, src);
                        }
                        updateBranchDropdown(base);
                        if (br && currentBranchSelect && Array.from(currentBranchSelect.options).some(o => o.value === br)) {
                            currentBranchSelect.value = br;
                            localStorage.setItem(`branch_${base}`, br);
                        }
                    }
                }
                recalculateActiveUser({ skipHistorySync: true });
                syncCurrentRouteUrl({ replace: true });
                loadStats();
                loadMemories();
                loadCodeGraph({ skipUrlSync: true });
                ensureGraphBuilderLoaded({ refreshHistory: true });
            });
        }

        // Unified KB Listeners
        if (btnKbAutoDiscover) btnKbAutoDiscover.addEventListener('click', autoDiscoverKbLayout);
        if (btnKbAddLayoutRow) btnKbAddLayoutRow.addEventListener('click', addKbLayoutRow);
        if (btnKbSaveLayout) btnKbSaveLayout.addEventListener('click', saveKbLayout);
        if (kbLayoutTableBody) {
            kbLayoutTableBody.addEventListener('click', (e) => {
                const removeBtn = e.target.closest('[data-kb-action="remove-row"]');
                if (!removeBtn) return;
                const rowEl = removeBtn.closest('tr[data-kb-row-index]');
                if (!rowEl) return;
                const idx = parseInt(rowEl.getAttribute('data-kb-row-index') || '-1', 10);
                removeKbLayoutRow(idx);
            });
            kbLayoutTableBody.addEventListener('input', syncKbLayoutEntriesFromDom);
            kbLayoutTableBody.addEventListener('change', (e) => {
                syncKbLayoutEntriesFromDom();
                if (e.target && e.target.matches && e.target.matches('[data-kb-field="enabled"]')) {
                    const rowEl = e.target.closest('tr[data-kb-row-index]');
                    if (rowEl) rowEl.classList.toggle('is-row-disabled', !e.target.checked);
                }
            });
        }
        if (kbBuildJobsBar) {
            kbBuildJobsBar.addEventListener('click', (e) => {
                const actionBtn = e.target.closest('[data-kb-job-action]');
                if (!actionBtn) return;
                const action = actionBtn.getAttribute('data-kb-job-action');
                const jobId = actionBtn.getAttribute('data-job-id') || '';
                if (!jobId) return;
                if (action === 'cancel') {
                    cancelKbBuildJob(jobId);
                } else if (action === 'dismiss') {
                    dismissKbBuildJob(jobId);
                }
            });
        }
        if (btnRunBuildKb) btnRunBuildKb.addEventListener('click', buildCompleteKb);
        if (btnScanKbFolderRag) {
            btnScanKbFolderRag.addEventListener('click', async () => {
                const folderPath = (kbWorkspacePath?.value || '').trim();
                try {
                    const mod = await import('./modules/doc_hub.js');
                    const openFn = mod?.openRagIngestModal || mod?.default?.openRagIngestModal || window.PBDocHub?.openRagIngestModal;
                    if (typeof openFn === 'function') {
                        openFn({ defaultTab: 'folder', folderPath });
                    }
                } catch (err) {
                    showToast(`Không thể mở trình quét RAG: ${err?.message || ''}`, 'error');
                }
            });
        }
        if (btnRefreshKbCoverage) btnRefreshKbCoverage.addEventListener('click', loadKbCoverage);
        if (btnRunKbTrace) btnRunKbTrace.addEventListener('click', runKbTrace);
        if (kbTraceTarget) {
            kbTraceTarget.addEventListener('keydown', (e) => {
                if (e.key === 'Enter') runKbTrace();
            });
        }

        // Dead legacy #pluginsTab and #v3TestingTab listeners removed

        // Profile & Security Listeners
        if (profileForm) profileForm.addEventListener('submit', saveMyProfile);
        if (changePasswordForm) changePasswordForm.addEventListener('submit', submitChangePassword);
        if (createApiKeyForm) createApiKeyForm.addEventListener('submit', submitCreateApiKey);
        if (btnRevokeOtherSessions) btnRevokeOtherSessions.addEventListener('click', revokeOtherSessions);

        // Dead legacy #authAdminTab listeners removed (IAM unified under /app/pm/team and /app/admin/audit)

        // Project Registry & Storage Topology Listeners
        const projectRegForm = document.getElementById('projectRegistryForm');
        if (projectRegForm) {
            projectRegForm.addEventListener('submit', saveProject);
        }
        if (regProjectIdInput) {
            regProjectIdInput.addEventListener('input', updateRegDbPreview);
            updateRegDbPreview();
        }
        if (btnRefreshTopology) {
            btnRefreshTopology.addEventListener('click', async () => {
                btnRefreshTopology.disabled = true;
                try {
                    await loadProjectsList();
                    await loadProjects();
                    showToast('Storage topology refreshed.', 'success', 2500);
                } finally {
                    btnRefreshTopology.disabled = false;
                }
            });
        }
        bindWsBindDialogEvents();

        // Multi-Source Hub & Cross-Source Relations Listeners
        if (btnRefreshSourcesHub) {
            btnRefreshSourcesHub.addEventListener('click', () => loadSourcesHub());
        }
        if (registerSourceForm) {
            registerSourceForm.addEventListener('submit', registerProjectSource);
        }
        if (bindSharedDocForm) {
            bindSharedDocForm.addEventListener('submit', bindSharedDocument);
        }
        if (createRelationForm) {
            createRelationForm.addEventListener('submit', createCrossSourceRelation);
        }
        if (btnRunAutoLinkSources) {
            btnRunAutoLinkSources.addEventListener('click', runAutoLinkSources);
        }
        if (relFilterStatus) {
            relFilterStatus.addEventListener('change', renderFilteredCrossSourceRelations);
        }
        if (relFilterType) {
            relFilterType.addEventListener('change', renderFilteredCrossSourceRelations);
        }
        if (relFilterText) {
            relFilterText.addEventListener('input', renderFilteredCrossSourceRelations);
        }
        if (upgradeSourceDialog) {
            const closeUpgradeBtn = upgradeSourceDialog.querySelector('[command="close"][commandfor="upgradeSourceDialog"]');
            if (closeUpgradeBtn) {
                closeUpgradeBtn.addEventListener('click', () => {
                    if (upgradeSourceDialog.open) upgradeSourceDialog.close('cancel');
                });
            }
            if (btnCancelUpgradeSource && btnCancelUpgradeSource !== closeUpgradeBtn) {
                btnCancelUpgradeSource.addEventListener('click', () => {
                    if (upgradeSourceDialog.open) upgradeSourceDialog.close('cancel');
                });
            }
        }
        if (upgradeSourceForm) {
            upgradeSourceForm.addEventListener('submit', submitUpgradeProjectSource);
        }
    }

    // =========================================================================
    // 11. Overview Stats & Hardware Telemetry
    // =========================================================================
    async function loadStats() {
        try {
            const res = await fetch(`/memory/stats?user_id=${encodeURIComponent(activeUser)}`);
            if (!res.ok) throw new Error(await extractErrorMessage(res, 'Failed to load stats'));
            const data = await res.json();

            if (backendStatus) backendStatus.textContent = 'Connected';
            if (totalMemories) totalMemories.textContent = data.total_memories || 0;
            if (totalFacts) totalFacts.textContent = data.total_temporal_facts || 0;
            gesHomeState.memoriesCount = data.total_memories ?? 0;
            gesHomeState.factsCount = data.total_temporal_facts ?? 0;
            renderGesHomePanel();

            if (sectorCounts) {
                sectorCounts.innerHTML = '';
                const rawSectors = data.sectors;
                const sectorEntries = Array.isArray(rawSectors)
                    ? rawSectors.map(item => {
                        if (item && typeof item === 'object') {
                            return [
                                toDisplayText(item.sector || item.name || item.primary_sector || 'unknown'),
                                item.count ?? item.total ?? 0
                            ];
                        }
                        return [toDisplayText(item, 'unknown'), 0];
                    })
                    : Object.entries(rawSectors || {}).map(([secName, count]) => [
                        secName,
                        (count && typeof count === 'object') ? (count.count ?? count.total ?? toDisplayText(count, '0')) : count
                    ]);

                if (sectorEntries.length === 0) {
                    sectorCounts.innerHTML = '<div class="sector-item placeholder-item">No memories stored</div>';
                } else {
                    for (const [secName, count] of sectorEntries) {
                        const secDiv = document.createElement('div');
                        secDiv.className = `sector-item ${escapeHTML(secName)}`;
                        secDiv.innerHTML = `
                            <span class="sector-name">${escapeHTML(secName)}</span>
                            <span class="sector-count mono-num">${escapeHTML(count)}</span>
                        `;
                        sectorCounts.appendChild(secDiv);
                    }
                }
            }

            if (activeTags) {
                activeTags.innerHTML = '';
                const tags = Array.isArray(data.tags) ? data.tags : [];
                if (tags.length === 0) {
                    activeTags.innerHTML = '<span class="placeholder-item">No tags</span>';
                } else {
                    tags.forEach(tag => {
                        const tagName = (tag && typeof tag === 'object')
                            ? toDisplayText(tag.tag || tag.name || tag.label || tag)
                            : toDisplayText(tag);
                        if (!tagName) return;
                        const tagCount = (tag && typeof tag === 'object' && tag.count !== undefined) ? ` (${tag.count})` : '';
                        const tagSpan = document.createElement('button');
                        tagSpan.type = 'button';
                        tagSpan.className = 'tag';
                        tagSpan.textContent = `${tagName}${tagCount}`;
                        tagSpan.addEventListener('click', () => {
                            if (searchQuery) searchQuery.value = `tag:${tagName}`;
                            navigateTo(buildContextualHref('/app/copilot', {
                                extraParams: { q: `tag:${tagName}` }
                            }));
                        });
                        activeTags.appendChild(tagSpan);
                    });
                }
            }
        } catch (err) {
            console.error('Stats loading error:', err);
        }
    }

    async function loadPluginSummary() {
        try {
            const { baseProject } = getProjectContext();
            const res = await fetch(`/plugins?project_id=${encodeURIComponent(baseProject)}&include_disabled=true`);
            if (!res.ok) return;
            const data = await res.json();
            const total = data.total_plugins ?? (data.plugins ? data.plugins.length : 0);
            const enabled = data.enabled_plugins ?? total;
            if (statActivePlugins) {
                statActivePlugins.textContent = `${enabled}/${total}`;
            }
            const navBadge = document.querySelector('#btnTabPlugins .nav-badge');
            if (navBadge) navBadge.textContent = String(total);
        } catch (err) {
            console.warn('Plugin summary fetch skipped:', err);
        }
    }

    function extractDeviceLabel(val) {
        if (val === null || val === undefined) return 'CPU';
        const raw = typeof val === 'object'
            ? (val.backend || val.device_str || val.device || val.engine || val.provider || 'cpu')
            : val;
        const key = String(raw || 'cpu').trim();
        const lower = key.toLowerCase();
        const labelMap = {
            numpy_blas_cpu: 'NumPy BLAS (CPU)',
            torch_mps: 'Apple Metal MPS',
            torch_cuda: 'PyTorch CUDA',
            cugraph_cuda: 'NVIDIA cuGraph',
            mps: 'Apple Metal MPS',
            coreml: 'Apple CoreML',
            cuda: 'CUDA',
            gpu: 'GPU',
            cpu: 'CPU',
            auto: 'Auto'
        };
        if (labelMap[lower]) return labelMap[lower];
        if (lower.startsWith('cuda:')) return `CUDA (${lower.slice(5)})`;
        if (lower.startsWith('gpu:')) return `GPU (${lower.slice(4)})`;
        return key;
    }

    async function loadHardwareStatus() {
        try {
            const res = await fetch('/graphify/hardware');
            if (!res.ok) throw new Error(await extractErrorMessage(res, 'Failed to inspect hardware'));
            const data = await res.json();
            lastHardwareStatus = data;

            const ocr = data.ocr || {};
            const graphify = data.graphify || {};
            const ocrHw = ocr.hardware || {};
            const gfHw = graphify.hardware || {};

            const osLabel = [gfHw.os || ocrHw.os, gfHw.arch || ocrHw.arch].filter(Boolean).join('/');
            const cpuCores = gfHw.cpu_count || ocrHw.cpu_count || '?';
            const accelParts = [];
            if (gfHw.cuda_available || ocrHw.cuda_available) {
                accelParts.push(`CUDA (${gfHw.cuda_device_count || 1})`);
            }
            if (gfHw.mps_available || ocrHw.mps_available || gfHw.apple_silicon) {
                accelParts.push('Apple MPS');
            }
            if (accelParts.length === 0) accelParts.push('CPU Only');

            const ocrDevLabel = extractDeviceLabel(ocr.resolved_device || ocr.config?.ocr_device || 'cpu');
            const gfBackendLabel = extractDeviceLabel(graphify.resolved_backend || graphify.config?.graphify_device || 'cpu');
            const endpoints = ocr.local_ai_endpoints || ocr.local_ai || {};
            const localAiParts = [];
            if (endpoints.ollama?.reachable || graphify.local_ai?.ollama_url) {
                localAiParts.push(endpoints.ollama?.reachable ? 'Ollama: Ready' : 'Ollama: Offline');
            }
            if (endpoints.openai_compatible?.reachable || graphify.local_ai?.local_ai_base_url) {
                localAiParts.push(endpoints.openai_compatible?.reachable ? 'Local LLM: Ready' : 'Local LLM: Configured');
            }
            if (localAiParts.length === 0) localAiParts.push('None detected');

            if (statComputeBackend) statComputeBackend.textContent = gfBackendLabel;
            if (headerHardwareBadge) {
                headerHardwareBadge.innerHTML = `<i class="fa-solid fa-microchip" aria-hidden="true"></i><span>${escapeHTML(gfBackendLabel)} &middot; ${escapeHTML(accelParts.join(' / '))}</span>`;
            }
            if (hwDashOcrDevice) {
                hwDashOcrDevice.textContent = `${ocrDevLabel} (${toDisplayText(ocr.config?.ocr_engine, 'auto')})`;
            }
            if (hwDashGraphBackend) {
                hwDashGraphBackend.textContent = `${gfBackendLabel} (${osLabel || 'host'}, ${cpuCores} cores)`;
            }
            if (hwDashAccelerators) {
                const gpuNames = Array.isArray(gfHw.gpu_names) ? gfHw.gpu_names.map(g => toDisplayText(g)).filter(Boolean) : [];
                const gpuList = gpuNames.length ? ` — ${gpuNames.join(', ')}` : '';
                hwDashAccelerators.textContent = `${accelParts.join(', ')}${gpuList}`;
            }
            if (hwDashLocalAi) {
                hwDashLocalAi.textContent = localAiParts.join(' | ');
            }

            renderHardwareDetailGrid(data);
        } catch (err) {
            console.warn('Hardware telemetry error:', err);
            if (hardwareDetailGrid) {
                hardwareDetailGrid.innerHTML = `<div class="placeholder-item">Unable to probe hardware: ${escapeHTML(err.message)}</div>`;
            }
        }
    }

    function renderHardwareDetailGrid(data) {
        if (!hardwareDetailGrid || !data) return;
        const ocr = data.ocr || {};
        const graphify = data.graphify || {};
        const gfHw = graphify.hardware || {};
        const ocrLibs = ocr.ocr_libraries || {};
        const gfLibs = graphify.libraries || {};
        const endpoints = ocr.local_ai_endpoints || ocr.local_ai || {};

        const availableOcrLibs = Object.entries(ocrLibs).filter(([, v]) => v).map(([k]) => k);
        const availableGfLibs = Object.entries(gfLibs)
            .filter(([k, v]) => typeof v === 'boolean' && v)
            .map(([k]) => k);

        const ocrDevLabel = extractDeviceLabel(ocr.resolved_device || ocr.config?.ocr_device || 'auto');
        const gfBackendLabel = extractDeviceLabel(graphify.resolved_backend || graphify.config?.graphify_device || 'cpu');
        const gpuNames = Array.isArray(gfHw.gpu_names) ? gfHw.gpu_names.map(g => toDisplayText(g)).filter(Boolean) : [];

        const cards = [
            { k: 'Host OS & Arch', v: `${toDisplayText(gfHw.os, 'unknown')} / ${toDisplayText(gfHw.arch, 'unknown')} (${gfHw.cpu_count || '?'} CPU cores)` },
            { k: 'GPU / Accelerators', v: `CUDA: ${gfHw.cuda_available ? `Yes (${gfHw.cuda_device_count})` : 'No'} · MPS: ${gfHw.mps_available ? 'Yes' : 'No'}${gpuNames.length ? ` · ${gpuNames.join(', ')}` : ''}` },
            { k: 'OCR Engine & Device', v: `Device: ${ocrDevLabel} · Engine: ${toDisplayText(ocr.config?.ocr_engine, 'auto')} · Precision: ${toDisplayText(ocr.config?.ocr_precision, 'fp32')}` },
            { k: 'OCR Libraries', v: availableOcrLibs.length ? availableOcrLibs.join(', ') : 'None installed' },
            { k: 'Graphify Compute Backend', v: `${gfBackendLabel} (Workers: ${graphify.config?.graphify_workers ?? 4}, Semantic: ${toDisplayText(graphify.config?.graphify_semantic_engine, 'auto')})` },
            { k: 'Graph & ML Libraries', v: availableGfLibs.length ? availableGfLibs.join(', ') : 'NumPy baseline' },
            { k: 'Local AI (Ollama)', v: `${endpoints.ollama?.reachable ? 'Reachable' : 'Offline'} (${toDisplayText(graphify.local_ai?.ollama_url || ocr.config?.ollama_url || endpoints.ollama?.base_url, 'http://localhost:11434')})` },
            { k: 'OpenAI-Compatible Local AI', v: graphify.local_ai?.local_ai_base_url ? `${endpoints.openai_compatible?.reachable ? 'Reachable' : 'Unreachable'} (${toDisplayText(graphify.local_ai.local_ai_base_url)})` : 'Not configured' }
        ];

        hardwareDetailGrid.innerHTML = cards.map(c => `
            <div class="telemetry-kv">
                <span class="telemetry-k">${escapeHTML(c.k)}</span>
                <span class="telemetry-v mono-num">${escapeHTML(c.v)}</span>
            </div>
        `).join('');
    }

    // =========================================================================
    // 12. Memories & Versioned Documents
    // =========================================================================
    async function loadMemories() {
        if (!memoriesFeed) return;
        memoriesFeed.innerHTML = '<div class="loader"><i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> Loading memories...</div>';
        try {
            const res = await fetch(`/memory/history?user_id=${encodeURIComponent(activeUser)}&limit=30`);
            if (!res.ok) throw new Error(await extractErrorMessage(res, 'Failed to load history'));
            const data = await res.json();
            loadedMemories = data.history || [];
            renderFilteredMemories();
        } catch (err) {
            memoriesFeed.innerHTML = `<div class="error-msg" style="display:block;">Error loading memories: ${escapeHTML(err.message)}</div>`;
        }
    }

    function renderFilteredMemories() {
        if (!memoriesFeed) return;
        const filterTerm = (memoryFilterInput?.value || '').trim().toLowerCase();
        const filtered = !filterTerm
            ? loadedMemories
            : loadedMemories.filter(node => {
                const content = String(node.content || '').toLowerCase();
                const sector = String(node.primary_sector || '').toLowerCase();
                const tags = String(node.tags || '').toLowerCase();
                return content.includes(filterTerm) || sector.includes(filterTerm) || tags.includes(filterTerm);
            });

        memoriesFeed.innerHTML = '';
        if (filtered.length === 0) {
            memoriesFeed.innerHTML = `
                <div class="empty-state">
                    <i class="fa-solid fa-folder-open" aria-hidden="true"></i>
                    <p>${filterTerm ? 'No memories match the active filter.' : 'No cognitive memories found for this project context.'}</p>
                </div>`;
            return;
        }

        filtered.forEach(node => {
            const nodeCard = document.createElement('div');
            nodeCard.className = `memory-node-card card ${escapeHTML(node.primary_sector || '')}`;

            const dateStr = new Date(node.created_at || Date.now()).toLocaleString();
            let tagsList = [];
            try {
                tagsList = Array.isArray(node.tags) ? node.tags : JSON.parse(node.tags || '[]');
            } catch (_) {
                tagsList = [];
            }

            let tagsHtml = '';
            if (tagsList && tagsList.length > 0) {
                tagsHtml = `<div class="memory-tags-row">${tagsList.map(t => `<span class="tag">${escapeHTML(t)}</span>`).join('')}</div>`;
            }

            const saliencePercent = Math.min(100, Math.max(0, (node.salience || 0.5) * 100));
            const actionButtonsHtml = userRole !== 'reader'
                ? `<div class="action-buttons-group">
                        <button type="button" class="btn btn-secondary btn-sm btn-reinforce" data-id="${escapeHTML(node.id)}"><i class="fa-solid fa-bolt" aria-hidden="true"></i> Reinforce</button>
                        <button type="button" class="btn btn-danger btn-sm btn-delete" data-id="${escapeHTML(node.id)}"><i class="fa-solid fa-trash" aria-hidden="true"></i> Delete</button>
                   </div>`
                : '';

            nodeCard.innerHTML = `
                <div class="memory-node-header">
                    <span class="memory-sector-tag">${escapeHTML(node.primary_sector || 'semantic')}</span>
                    <div class="memory-meta">
                        <span><i class="fa-regular fa-clock" aria-hidden="true"></i> ${escapeHTML(dateStr)}</span>
                        <span>ID: ${escapeHTML(String(node.id || '').substring(0, 8))}...</span>
                    </div>
                </div>
                <div class="memory-content">${escapeHTML(node.content)}</div>
                ${tagsHtml}
                <div class="memory-actions">
                    <div class="salience-indicator" title="Salience measures memory strength & relevance">
                        <span>Salience: ${round(node.salience, 2)}</span>
                        <div class="salience-bar-bg">
                            <div class="salience-bar-fill" style="width: ${saliencePercent}%"></div>
                        </div>
                    </div>
                    ${actionButtonsHtml}
                </div>
            `;

            if (userRole !== 'reader') {
                const reinforceBtn = nodeCard.querySelector('.btn-reinforce');
                const deleteBtn = nodeCard.querySelector('.btn-delete');
                if (reinforceBtn) reinforceBtn.addEventListener('click', () => reinforceMemory(node.id));
                if (deleteBtn) deleteBtn.addEventListener('click', () => deleteMemory(node.id));
            }

            memoriesFeed.appendChild(nodeCard);
        });
    }

    async function saveMemory() {
        if (activeUser.includes('%')) {
            showToast("Cannot store memories when 'All Branches' is selected. Please select a specific branch.", 'warning');
            return;
        }
        const content = (newMemoryContent?.value || '').trim();
        if (!content) {
            showToast('Memory content cannot be empty.', 'warning');
            return;
        }

        const tags = (newMemoryTags?.value || '').split(',').map(t => t.trim()).filter(Boolean);

        if (btnSaveMemory) {
            btnSaveMemory.disabled = true;
            btnSaveMemory.innerHTML = '<i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> Storing...';
        }

        try {
            const res = await fetch('/memory/add', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    content,
                    user_id: activeUser,
                    tags,
                    metadata: { source: 'dashboard' },
                    author: (currentUser?.value || '').trim()
                })
            });
            if (!res.ok) throw new Error(await extractErrorMessage(res, 'Failed to store memory.'));

            if (newMemoryContent) newMemoryContent.value = '';
            if (newMemoryTags) newMemoryTags.value = '';

            showToast('Cognitive memory stored.', 'success');
            loadStats();
            await loadMemories();
        } catch (err) {
            showToast(err.message, 'error');
        } finally {
            if (btnSaveMemory) {
                btnSaveMemory.disabled = false;
                btnSaveMemory.innerHTML = '<i class="fa-solid fa-floppy-disk" aria-hidden="true"></i> Store Memory';
            }
        }
    }

    async function deleteMemory(id) {
        const ok = await confirmAction({
            title: 'Delete Memory Node',
            message: 'Are you sure you want to permanently delete this memory node?',
            confirmLabel: 'Delete Memory',
            danger: true
        });
        if (!ok) return;

        try {
            const res = await fetch(`/memory/${encodeURIComponent(id)}`, { method: 'DELETE' });
            if (!res.ok) throw new Error(await extractErrorMessage(res, 'Failed to delete memory.'));
            showToast('Memory deleted.', 'success');
            loadStats();
            await loadMemories();
        } catch (err) {
            showToast(err.message, 'error');
        }
    }

    async function reinforceMemory(id) {
        try {
            const res = await fetch(`/memory/${encodeURIComponent(id)}/reinforce`, { method: 'POST' });
            if (!res.ok) throw new Error(await extractErrorMessage(res, 'Failed to reinforce memory.'));
            showToast('Memory salience reinforced.', 'success', 2500);
            await loadMemories();
        } catch (err) {
            showToast(err.message, 'error');
        }
    }

    async function deleteAllMemories() {
        const ok = await confirmAction({
            title: 'Clear All Project Memories',
            message: `WARNING: This will permanently remove all cognitive memories, temporal facts, and index entries for '${activeUser}'.`,
            confirmLabel: 'Clear All Memories',
            danger: true
        });
        if (!ok) return;

        try {
            const res = await fetch('/memory/delete_all', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ user_id: activeUser })
            });
            if (!res.ok) throw new Error(await extractErrorMessage(res, 'Failed to delete memories.'));
            showToast(`All memories cleared for ${activeUser}.`, 'success');
            loadStats();
            await loadMemories();
        } catch (err) {
            showToast(err.message, 'error');
        }
    }

    function handleFileSelect() {
        if (!docUploadFile || !uploadStatusText) return;
        if (docUploadFile.files.length > 0) {
            const file = docUploadFile.files[0];
            uploadStatusText.innerHTML = `<strong>Selected:</strong> ${escapeHTML(file.name)} (${(file.size / 1024).toFixed(1)} KB)`;
        } else {
            uploadStatusText.textContent = 'Click to select PDF, DOCX, XLSX, PPTX, CSV, MD, or Image';
        }
    }

    async function uploadDocument() {
        if (!docUploadFile || docUploadFile.files.length === 0) {
            showToast('Please select a file to upload first.', 'warning');
            return;
        }
        if (activeUser.includes('%')) {
            showToast("Cannot upload documents when 'All Branches' is selected. Please select a specific branch.", 'warning');
            return;
        }

        const file = docUploadFile.files[0];
        const tags = (docUploadTags?.value || '').trim();
        const { baseProject, sourceId, branch } = getProjectContext();
        const scopeVal = docUploadScope ? docUploadScope.value : (sourceId === '__shared__' ? 'project_shared' : 'source');
        const docRoleVal = docUploadRole ? docUploadRole.value : 'general';

        if (btnUploadDoc) {
            btnUploadDoc.disabled = true;
            btnUploadDoc.innerHTML = '<i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> Uploading...';
        }

        const formData = new FormData();
        formData.append('file', file);
        formData.append('project_id', baseProject);
        formData.append('branch', branch);
        formData.append('tags', tags);
        formData.append('author', (currentUser?.value || '').trim());
        formData.append('scope', scopeVal);
        formData.append('doc_role', docRoleVal);
        if (scopeVal === 'project_shared') {
            formData.append('source_id', '__shared__');
        } else if (sourceId) {
            formData.append('source_id', sourceId);
        }
        formData.append('ocr_engine', docOcrEngine ? docOcrEngine.value : 'auto');
        formData.append('ocr_device', docOcrDevice ? docOcrDevice.value : 'auto');

        try {
            const res = await fetch('/sources/upload', {
                method: 'POST',
                body: formData
            });
            if (!res.ok) {
                throw new Error(await extractErrorMessage(res, 'Upload failed.'));
            }
            const data = await res.json();
            showToast(
                `Parsed '${file.name}' (${data.doc_version || 'v1'}: ${data.new_units ?? 0} new, ${data.reused_units ?? 0} reused units).`,
                'success'
            );

            docUploadFile.value = '';
            if (docUploadTags) docUploadTags.value = '';
            handleFileSelect();

            loadStats();
            loadMemories();
            loadIngestedDocuments();
        } catch (err) {
            showToast('Upload error: ' + err.message, 'error');
        } finally {
            if (btnUploadDoc) {
                btnUploadDoc.disabled = false;
                btnUploadDoc.innerHTML = '<i class="fa-solid fa-upload" aria-hidden="true"></i> Upload &amp; Parse';
            }
        }
    }

    async function loadIngestedDocuments() {
        if (!ingestedDocsList) return;
        const { baseProject, sourceId, rawBranch } = getProjectContext();
        ingestedDocsList.innerHTML = '<div class="loader"><i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> Loading documents...</div>';

        try {
            const params = new URLSearchParams({ project_id: baseProject, status: 'all', include_shared: 'true' });
            if (rawBranch && rawBranch !== '%') {
                params.set('branch', rawBranch);
            }
            if (sourceId) {
                params.set('source_id', sourceId);
            }
            const res = await fetch(`/sources/documents?${params.toString()}`);
            if (!res.ok) throw new Error(await extractErrorMessage(res, 'Failed to load ingested documents'));
            const data = await res.json();
            const docs = data.documents || [];

            ingestedDocsList.innerHTML = '';
            if (docs.length === 0) {
                ingestedDocsList.innerHTML = '<div class="placeholder-item">No versioned documents ingested for this project yet.</div>';
                return;
            }

            docs.forEach(doc => {
                const row = document.createElement('div');
                row.className = 'account-item';
                row.style.flexDirection = 'column';
                row.style.alignItems = 'stretch';

                const ts = formatEpochTimestamp(doc.created_at, 'N/A');
                const unitCount = Array.isArray(doc.units) ? doc.units.length : (doc.total_units ?? doc.units ?? 0);
                const docSrc = toDisplayText(doc.source_id || doc.metadata?.source_id, '').trim();
                const docScope = toDisplayText(doc.scope || doc.metadata?.scope, '').trim();
                const docRole = toDisplayText(doc.doc_role || doc.metadata?.doc_role, '').trim();
                const sourceBadgeHtml = (docSrc === '__shared__' || docScope === 'project_shared')
                    ? '<span class="provenance-pill provenance-shared"><i class="fa-solid fa-book-open" aria-hidden="true"></i> __shared__</span>'
                    : (docSrc && docSrc !== '__default__'
                        ? `<span class="provenance-pill provenance-source">${escapeHTML(docSrc)}</span>`
                        : '');
                const roleBadgeHtml = (docRole && docRole !== 'general')
                    ? `<span class="nav-badge mono-num">${escapeHTML(docRole)}</span>`
                    : '';
                const metaSummary = (doc.metadata && typeof doc.metadata === 'object' && Object.keys(doc.metadata).length > 0)
                    ? `<span>Meta: ${escapeHTML(formatDetailsSummary(doc.metadata))}</span>`
                    : '';
                row.innerHTML = `
                    <div class="card-header-action" style="margin-bottom: 0.25rem;">
                        <div class="account-title-row">
                            <span class="account-username code-font">${escapeHTML(doc.filename || doc.doc_key)}</span>
                            <span class="status-tag info">${escapeHTML(doc.version || 'v1')}</span>
                            <span class="status-tag ${doc.status === 'active' ? 'success' : 'warning'}">${escapeHTML(doc.status || 'active')}</span>
                            <span class="nav-badge mono-num">${escapeHTML(doc.branch || 'main')}</span>
                            ${sourceBadgeHtml}
                            ${roleBadgeHtml}
                        </div>
                        <button type="button" class="btn btn-secondary btn-sm btn-doc-versions">
                            <i class="fa-solid fa-clock-rotate-left" aria-hidden="true"></i> Version History
                        </button>
                    </div>
                    <div class="memory-meta">
                        <span>Key: ${escapeHTML(doc.doc_key)}</span>
                        <span>Units: ${escapeHTML(unitCount)} (${escapeHTML(doc.reused_units ?? 0)} reused, ${escapeHTML(doc.new_units ?? 0)} new)</span>
                        <span>Updated: ${escapeHTML(ts)}</span>
                        ${metaSummary}
                    </div>
                    <div class="doc-versions-drawer" hidden style="margin-top: 0.5rem;"></div>
                `;

                const verBtn = row.querySelector('.btn-doc-versions');
                const drawer = row.querySelector('.doc-versions-drawer');
                if (verBtn && drawer) {
                    verBtn.addEventListener('click', async () => {
                        if (!drawer.hidden) {
                            drawer.hidden = true;
                            return;
                        }
                        drawer.hidden = false;
                        drawer.innerHTML = '<div class="placeholder-item">Loading version history...</div>';
                        try {
                            const vParams = new URLSearchParams({ project_id: baseProject });
                            if (doc.branch) vParams.set('branch', doc.branch);
                            const vRes = await fetch(`/sources/documents/${encodeURIComponent(doc.doc_key)}/versions?${vParams.toString()}`);
                            if (!vRes.ok) throw new Error(await extractErrorMessage(vRes, 'Failed to load versions'));
                            const vData = await vRes.json();
                            const versions = vData.versions || [];
                            if (versions.length === 0) {
                                drawer.innerHTML = '<div class="placeholder-item">No version rows found.</div>';
                                return;
                            }
                            drawer.innerHTML = versions.map(v => {
                                const vTime = formatEpochTimestamp(v.created_at, 'N/A');
                                const changedSummary = Array.isArray(v.changed_units) && v.changed_units.length > 0
                                    ? ` · Changed: ${escapeHTML(toDisplayText(v.changed_units))}`
                                    : '';
                                return `
                                    <div class="telemetry-kv" style="margin-top: 0.35rem;">
                                        <span class="telemetry-k">${escapeHTML(v.version)} · ${escapeHTML(v.status || '')} · ${escapeHTML(vTime)}</span>
                                        <span class="telemetry-v mono-num">SHA: ${escapeHTML(String(v.file_sha256 || '').slice(0, 16))}... · Total: ${escapeHTML(v.total_units ?? 0)} · Reused: ${escapeHTML(v.reused_units ?? 0)} · New: ${escapeHTML(v.new_units ?? 0)} · Deleted: ${escapeHTML(v.deleted_units ?? 0)}${changedSummary}</span>
                                    </div>
                                `;
                            }).join('');
                        } catch (err) {
                            drawer.innerHTML = `<div class="error-msg" style="display:block;">${escapeHTML(err.message)}</div>`;
                        }
                    });
                }

                ingestedDocsList.appendChild(row);
            });
        } catch (err) {
            ingestedDocsList.innerHTML = `<div class="error-msg" style="display:block;">Failed to load documents: ${escapeHTML(err.message)}</div>`;
        }
    }

    // =========================================================================
    // 12B. AI & LLM Provider Settings Modal
    // =========================================================================
    function getShortProviderLabel(provider) {
        const key = String(provider || '').toLowerCase();
        if (key === 'local_rag') return 'Local RAG';
        if (key === 'gemini') return 'Gemini';
        if (key === 'openai') return 'OpenAI';
        if (key === 'ollama') return 'Ollama';
        if (key === 'minimax') return 'MiniMax';
        if (key === 'local_ai') return 'Local AI';
        return toDisplayText(provider, 'Auto');
    }

    function updateAiEngineBadges(settings) {
        if (!settings) return;
        const resolved = settings.resolved_provider || 'local_rag';
        const shortResolved = getShortProviderLabel(resolved);
        const mode = settings.provider || 'auto';
        const fullLabel = toDisplayText(settings.resolved_label, shortResolved);
        const searchText = mode === 'auto' ? `Engine: Auto (${shortResolved})` : `Engine: ${shortResolved}`;
        const copilotText = mode === 'auto' ? `Engine: Auto (${shortResolved})` : `Engine: ${shortResolved}`;
        const tagClass = resolved === 'local_rag' ? 'status-tag info' : 'status-tag success';

        if (searchActiveAiBadge) {
            searchActiveAiBadge.textContent = searchText;
            searchActiveAiBadge.className = tagClass;
            searchActiveAiBadge.title = fullLabel;
        }
        if (copilotActiveAiBadge) {
            copilotActiveAiBadge.textContent = copilotText;
            copilotActiveAiBadge.className = tagClass;
            copilotActiveAiBadge.title = fullLabel;
        }
    }

    function renderAiStatusSummaryHtml(data) {
        const resolvedProvider = data.resolved_provider || 'local_rag';
        const resolvedLabel = toDisplayText(data.resolved_label, getShortProviderLabel(resolvedProvider));
        const engineTagClass = resolvedProvider === 'local_rag' ? 'info' : 'success';

        const geminiText = data.has_gemini_key
            ? `Gemini: ${toDisplayText(data.gemini_key_masked, 'Configured')}`
            : 'Gemini: No key';
        const openaiText = data.has_openai_key
            ? `OpenAI: ${toDisplayText(data.openai_key_masked, 'Configured')}`
            : 'OpenAI: No key';

        const ollamaModels = Array.isArray(data.ollama_models)
            ? data.ollama_models.map(m => toDisplayText(m)).filter(Boolean)
            : [];
        const ollamaText = data.ollama_reachable
            ? `Ollama: Ready (${ollamaModels.length > 0 ? ollamaModels.slice(0, 3).join(', ') + (ollamaModels.length > 3 ? ` +${ollamaModels.length - 3}` : '') : '0 models'})`
            : 'Ollama: Offline';

        return `
            <span class="status-tag ${engineTagClass}">Resolved: ${escapeHTML(resolvedLabel)}</span>
            <span class="status-tag ${data.has_gemini_key ? 'success' : 'warning'}">${escapeHTML(geminiText)}</span>
            <span class="status-tag ${data.has_openai_key ? 'success' : 'warning'}">${escapeHTML(openaiText)}</span>
            <span class="status-tag ${data.ollama_reachable ? 'success' : 'info'}">${escapeHTML(ollamaText)}</span>
        `;
    }

    function renderAiSettingsStatusBanner(data) {
        if (!data) return;
        const summaryHtml = renderAiStatusSummaryHtml(data);
        if (aiSettingsStatusBanner) {
            const summaryEl = aiSettingsStatusBanner.querySelector('.ai-status-summary');
            if (summaryEl) summaryEl.innerHTML = summaryHtml;
        }
    }

    function populateAiFormByPrefix(prefix, data) {
        if (!data) return;
        const el = (suffix) => document.getElementById(`${prefix}${suffix}`);

        const providerSel = el('ProviderSelect');
        const embedSel = el('EmbedSelect');
        const fallbackChk = el('FallbackLocalRag');
        if (providerSel) providerSel.value = data.provider || 'auto';
        if (embedSel) embedSel.value = data.emb_kind || 'synthetic';
        if (fallbackChk) fallbackChk.checked = data.fallback_to_local_rag !== false;

        const geminiKey = el('GeminiKey');
        const clearGemini = el('ClearGeminiKey');
        const geminiHint = el('GeminiKeyHint');
        const geminiModel = el('GeminiModel');
        const geminiBase = el('GeminiBaseUrl');
        if (geminiKey) geminiKey.value = '';
        if (clearGemini) clearGemini.checked = false;
        if (geminiHint) {
            geminiHint.textContent = data.has_gemini_key
                ? `Saved: ${toDisplayText(data.gemini_key_masked, 'Configured')}`
                : 'Not configured';
        }
        if (geminiModel) geminiModel.value = toDisplayText(data.gemini_model, 'gemini-2.5-flash');
        if (geminiBase) geminiBase.value = toDisplayText(data.gemini_base_url, '');

        const openaiKey = el('OpenaiKey');
        const clearOpenai = el('ClearOpenaiKey');
        const openaiHint = el('OpenaiKeyHint');
        const openaiBase = el('OpenaiBaseUrl');
        const openaiModel = el('OpenaiModel');
        if (openaiKey) openaiKey.value = '';
        if (clearOpenai) clearOpenai.checked = false;
        if (openaiHint) {
            openaiHint.textContent = data.has_openai_key
                ? `Saved: ${toDisplayText(data.openai_key_masked, 'Configured')}`
                : 'Not configured';
        }
        if (openaiBase) openaiBase.value = toDisplayText(data.openai_base_url, 'https://api.openai.com/v1');
        if (openaiModel) openaiModel.value = toDisplayText(data.openai_model, 'gpt-4o-mini');

        const ollamaUrl = el('OllamaUrl');
        const ollamaModel = el('OllamaModel');
        const ollamaVision = el('OllamaVisionModel');
        if (ollamaUrl) ollamaUrl.value = toDisplayText(data.ollama_url, 'http://localhost:11434');
        if (ollamaModel) ollamaModel.value = toDisplayText(data.ollama_model, 'llama3.2');
        if (ollamaVision) ollamaVision.value = toDisplayText(data.ollama_vision_model, 'qwen2.5vl:7b');

        const localBase = el('LocalAiBaseUrl');
        const localModel = el('LocalAiModel');
        const localKey = el('LocalAiKey');
        const clearLocal = el('ClearLocalAiKey');
        const localHint = el('LocalAiKeyHint');
        if (localBase) localBase.value = toDisplayText(data.local_ai_base_url, '');
        if (localModel) localModel.value = toDisplayText(data.local_ai_model, '');
        if (localKey) localKey.value = '';
        if (clearLocal) clearLocal.checked = false;
        if (localHint) {
            localHint.textContent = data.has_local_ai_key ? 'Saved (hidden)' : 'Not configured';
        }
    }

    function populateAiSettingsForm(data) {
        if (!data) return;
        if (ollamaModelSuggestions) {
            const models = Array.isArray(data.ollama_models)
                ? data.ollama_models.map(m => toDisplayText(m)).filter(Boolean)
                : [];
            ollamaModelSuggestions.innerHTML = models
                .map(m => `<option value="${escapeHTML(m)}"></option>`)
                .join('');
        }
        populateAiFormByPrefix('ai', data);
    }

    function collectAiSettingsPayload(prefix = 'ai') {
        const el = (suffix) => document.getElementById(`${prefix}${suffix}`);
        const providerSel = el('ProviderSelect');
        const fallbackChk = el('FallbackLocalRag');
        const embedSel = el('EmbedSelect');
        const geminiKey = el('GeminiKey');
        const clearGemini = el('ClearGeminiKey');
        const geminiModel = el('GeminiModel');
        const geminiBase = el('GeminiBaseUrl');
        const openaiKey = el('OpenaiKey');
        const clearOpenai = el('ClearOpenaiKey');
        const openaiBase = el('OpenaiBaseUrl');
        const openaiModel = el('OpenaiModel');
        const ollamaUrl = el('OllamaUrl');
        const ollamaModel = el('OllamaModel');
        const ollamaVision = el('OllamaVisionModel');
        const localBase = el('LocalAiBaseUrl');
        const localModel = el('LocalAiModel');
        const localKey = el('LocalAiKey');
        const clearLocal = el('ClearLocalAiKey');

        return {
            provider: providerSel ? providerSel.value : 'auto',
            fallback_to_local_rag: fallbackChk ? Boolean(fallbackChk.checked) : true,
            emb_kind: embedSel ? embedSel.value : 'synthetic',
            gemini_key: geminiKey ? geminiKey.value.trim() : '',
            clear_gemini_key: clearGemini ? Boolean(clearGemini.checked) : false,
            gemini_model: (geminiModel?.value || '').trim() || 'gemini-2.5-flash',
            gemini_base_url: (geminiBase?.value || '').trim(),
            openai_key: openaiKey ? openaiKey.value.trim() : '',
            clear_openai_key: clearOpenai ? Boolean(clearOpenai.checked) : false,
            openai_base_url: (openaiBase?.value || '').trim() || 'https://api.openai.com/v1',
            openai_model: (openaiModel?.value || '').trim() || 'gpt-4o-mini',
            ollama_url: (ollamaUrl?.value || '').trim() || 'http://localhost:11434',
            ollama_model: (ollamaModel?.value || '').trim() || 'llama3.2',
            ollama_vision_model: (ollamaVision?.value || '').trim() || 'qwen2.5vl:7b',
            local_ai_base_url: (localBase?.value || '').trim(),
            local_ai_model: (localModel?.value || '').trim(),
            local_ai_api_key: localKey ? localKey.value.trim() : '',
            clear_local_ai_key: clearLocal ? Boolean(clearLocal.checked) : false
        };
    }

    async function loadAiSettings({ probeOllama = false } = {}) {
        try {
            const res = await fetch(`/pm/ai-settings?probe_ollama=${probeOllama ? 'true' : 'false'}&project_id=${encodeURIComponent(getActiveProjectIdOrFallback())}`);
            if (!res.ok) return null;
            const data = await res.json();
            currentAiSettings = data;
            updateAiEngineBadges(data);
            renderAiSettingsStatusBanner(data);
            populateAiSettingsForm(data);
            return data;
        } catch (err) {
            console.warn('AI settings fetch failed:', err);
            return null;
        }
    }

    async function testAiSettingsConnection(prefix = 'ai') {
        const outputEl = aiSettingsTestOutput;
        const btnEl = btnTestAiSettings;
        if (!outputEl) return;

        const origHtml = btnEl ? btnEl.innerHTML : '';
        if (btnEl) {
            btnEl.disabled = true;
            btnEl.innerHTML = '<i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> Testing...';
        }
        outputEl.hidden = false;
        outputEl.className = 'ai-test-banner';
        outputEl.innerHTML = '<i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> Probing AI provider connection...';

        try {
            const res = await fetch('/pm/ai-settings/test', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(collectAiSettingsPayload(prefix))
            });
            const data = await res.json().catch(() => ({}));
            if (!res.ok || !data.ok) {
                const errText = toDisplayText(data?.error || data?.detail, `Test failed (HTTP ${res.status})`);
                outputEl.className = 'ai-test-banner is-error';
                outputEl.innerHTML = `
                    <div class="ai-test-meta">
                        <i class="fa-solid fa-circle-xmark" aria-hidden="true"></i>
                        <span>Connection Test Failed</span>
                        ${data?.provider_used ? `<span class="status-tag danger">${escapeHTML(toDisplayText(data.provider_used))}</span>` : ''}
                    </div>
                    <div class="ai-test-reply">${escapeHTML(errText)}</div>
                `;
                return;
            }

            const providerUsed = toDisplayText(data.provider_used, 'local_rag');
            const modelUsed = toDisplayText(data.model_used, '');
            const latency = data.latency_ms !== undefined && data.latency_ms !== null ? `${round(data.latency_ms, 1)} ms` : '';
            const replyPreview = toDisplayText(data.reply, 'OK');
            outputEl.className = 'ai-test-banner is-success';
            outputEl.innerHTML = `
                <div class="ai-test-meta">
                    <i class="fa-solid fa-circle-check" aria-hidden="true"></i>
                    <span>Connection Verified</span>
                    <span class="status-tag success">${escapeHTML(providerUsed)}</span>
                    ${modelUsed ? `<span class="status-tag info">${escapeHTML(modelUsed)}</span>` : ''}
                    ${latency ? `<span class="status-tag info mono-num">${escapeHTML(latency)}</span>` : ''}
                </div>
                <div class="ai-test-reply">${escapeHTML(replyPreview)}</div>
            `;
        } catch (err) {
            outputEl.className = 'ai-test-banner is-error';
            outputEl.innerHTML = `
                <div class="ai-test-meta">
                    <i class="fa-solid fa-circle-xmark" aria-hidden="true"></i>
                    <span>Connection Test Failed</span>
                </div>
                <div class="ai-test-reply">${escapeHTML(toDisplayText(err?.message, 'Network error'))}</div>
            `;
        } finally {
            if (btnEl) {
                btnEl.disabled = false;
                btnEl.innerHTML = origHtml || '<i class="fa-solid fa-plug-circle-check" aria-hidden="true"></i> Test Connection';
            }
        }
    }

    async function saveAiSettings(e, prefix = 'ai') {
        e.preventDefault();
        const btnEl = btnSaveAiSettings;
        const origHtml = btnEl ? btnEl.innerHTML : '';
        if (btnEl) {
            btnEl.disabled = true;
            btnEl.innerHTML = '<i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> Saving...';
        }

        try {
            const res = await fetch('/pm/ai-settings', {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(collectAiSettingsPayload(prefix))
            });
            if (!res.ok) {
                throw new Error(await extractErrorMessage(res, 'Failed to save AI & LLM settings.'));
            }
            const updated = await res.json();
            currentAiSettings = updated;
            updateAiEngineBadges(updated);
            renderAiSettingsStatusBanner(updated);
            populateAiSettingsForm(updated);
            if (aiSettingsDialog?.open) {
                aiSettingsDialog.close('saved');
            }
            const label = toDisplayText(updated.resolved_label || updated.provider, 'updated');
            showToast(`AI & LLM settings saved (${label}).`, 'success');
        } catch (err) {
            showToast('Failed to save AI settings: ' + err.message, 'error');
        } finally {
            if (btnEl) {
                btnEl.disabled = false;
                btnEl.innerHTML = origHtml || '<i class="fa-solid fa-floppy-disk" aria-hidden="true"></i> Save Settings';
            }
        }
    }

    // =========================================================================
    // 13. Semantic Search & PM Copilot
    // =========================================================================
    function buildProvenancePillsHtml(item) {
        if (!item || typeof item !== 'object') return '';
        const pills = [];
        const srcId = toDisplayText(item.source_id || item.metadata?.source_id, '').trim();
        const scope = toDisplayText(item.scope || item.metadata?.scope, '').trim();
        const isShared = srcId === '__shared__' || scope === 'project_shared';
        if (isShared) {
            pills.push('<span class="provenance-pill provenance-shared"><i class="fa-solid fa-book-open" aria-hidden="true"></i> Shared Project Doc</span>');
        } else if (srcId && srcId !== '__default__') {
            pills.push(`<span class="provenance-pill provenance-source"><i class="fa-solid fa-cube" aria-hidden="true"></i> ${escapeHTML(srcId)}</span>`);
        }
        const via = item.via_relation;
        if (via && typeof via === 'object') {
            const relType = toDisplayText(via.relation_type, 'related').trim();
            const contractKey = toDisplayText(via.contract_key, '').trim();
            const viaText = contractKey ? `via ${relType} ${contractKey}` : `via ${relType}`;
            pills.push(`<span class="provenance-pill provenance-via"><i class="fa-solid fa-link" aria-hidden="true"></i> ${escapeHTML(viaText)}</span>`);
        }
        return pills.length > 0 ? `<div class="provenance-pills-row">${pills.join('')}</div>` : '';
    }

    function buildActiveScopeBadgeHtml(activeScope) {
        if (!activeScope) return '';
        let text = '';
        if (typeof activeScope === 'string') {
            text = activeScope.trim();
        } else if (typeof activeScope === 'object') {
            const scopedCount = activeScope.selected_count ?? activeScope.effective_docs_count ?? activeScope.doc_count ?? (Array.isArray(activeScope.doc_keys) ? activeScope.doc_keys.length : null);
            const authCount = activeScope.authorized_docs_count ?? activeScope.authorized_count ?? activeScope.total_authorized ?? null;
            const scopeName = toDisplayText(activeScope.working_set_name ?? activeScope.name ?? '', '').trim();
            const isScoped = Boolean(activeScope.working_set_id || (Array.isArray(activeScope.doc_keys) && activeScope.doc_keys.length > 0) || scopeName || (scopedCount !== null && authCount !== null && Number(scopedCount) < Number(authCount)));
            if (scopedCount !== null && authCount !== null) {
                const prefix = isScoped ? '🎯 Scoped to' : '📚 Scoped to';
                text = `${prefix} ${scopedCount} / ${authCount} authorized docs${scopeName ? ` (${scopeName})` : ''}`;
            } else if (scopedCount !== null) {
                text = `🎯 Scoped to ${scopedCount} docs${scopeName ? ` (${scopeName})` : ''}`;
            } else if (authCount !== null) {
                text = `📚 Scoped to All ${authCount} authorized docs`;
            } else if (activeScope.label) {
                text = toDisplayText(activeScope.label, '').trim();
            }
        }
        if (!text) return '';
        return `<div class="active-scope-pill" style="display:inline-flex;align-items:center;gap:0.4rem;padding:0.24rem 0.65rem;margin-bottom:0.6rem;border-radius:999px;border:1px solid var(--border-subtle);background:var(--brand-tint);color:var(--brand);font-size:0.78rem;font-weight:600;">${escapeHTML(text)}</div>`;
    }

    async function performSearch({ skipUrlSync = false } = {}) {
        const query = (searchQuery?.value || '').trim();
        if (!query || !searchResults) return;
        if (!skipUrlSync) {
            syncCurrentRouteUrl({ replace: true });
        }

        searchResults.innerHTML = '<div class="loader"><i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> Searching ProjectBrain...</div>';
        const modeEl = document.querySelector('input[name="searchMode"]:checked');
        const mode = modeEl ? modeEl.value : 'rag';
        const { sourceId } = getProjectContext();
        const wbCtx = PBWorkbench.getContext();
        const scopedDocKeys = Array.isArray(wbCtx.selectedDocKeys) && wbCtx.selectedDocKeys.length > 0
            ? wbCtx.selectedDocKeys
            : null;
        const includeSharedDocs = searchIncludeSharedDocs ? Boolean(searchIncludeSharedDocs.checked) : true;
        const parsedDepth = searchRelationDepth ? parseInt(searchRelationDepth.value, 10) : 1;
        const relationDepth = Number.isFinite(parsedDepth) ? parsedDepth : 1;

        try {
            if (mode === 'rag') {
                const res = await fetch('/pm/search', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        query,
                        user_id: activeUser,
                        author: (currentUser?.value || '').trim(),
                        source_id: sourceId || null,
                        include_shared_docs: includeSharedDocs,
                        relation_depth: relationDepth,
                        working_set_id: wbCtx.workingSetId || null,
                        doc_keys: scopedDocKeys
                    })
                });
                if (!res.ok) {
                    const detail = await extractErrorMessage(res, 'Failed to query AI semantic search.');
                    throw new Error(detail);
                }
                const data = await res.json();

                searchResults.innerHTML = '';
                const scopeBadgeHtml = buildActiveScopeBadgeHtml(data.active_scope);
                if (scopeBadgeHtml) {
                    searchResults.insertAdjacentHTML('beforeend', scopeBadgeHtml);
                }
                const providerLabel = toDisplayText(data.provider_label, 'AI RAG Synthesis');
                const modelUsed = toDisplayText(data.model_used, '');
                const fallbackReason = toDisplayText(data.fallback_reason, '').trim();

                const ragCard = document.createElement('div');
                ragCard.className = 'card rag-response-card';
                ragCard.innerHTML = `
                    <div class="rag-header">
                        <div class="rag-header-title">
                            <i class="fa-solid fa-wand-magic-sparkles" aria-hidden="true"></i>
                            <span>AI Answer</span>
                            <span class="status-tag info">${escapeHTML(providerLabel)}</span>
                            ${modelUsed ? `<span class="status-tag info">${escapeHTML(modelUsed)}</span>` : ''}
                        </div>
                        <button type="button" class="btn btn-secondary btn-sm" data-open-ai-settings="true">
                            <i class="fa-solid fa-sliders" aria-hidden="true"></i> Configure AI
                        </button>
                    </div>
                    ${fallbackReason ? `
                        <div class="ai-fallback-banner" role="status">
                            <i class="fa-solid fa-circle-info" aria-hidden="true"></i>
                            <span>Fell back cleanly to Local RAG: ${escapeHTML(fallbackReason)}</span>
                        </div>
                    ` : ''}
                    <div class="rag-body">${formatMarkdownLike(data.results || '')}</div>
                `;
                searchResults.appendChild(ragCard);

                const graphMatches = Array.isArray(data.graph_matches) ? data.graph_matches : [];
                if (graphMatches.length > 0) {
                    const graphHeader = document.createElement('h3');
                    graphHeader.className = 'subsection-heading';
                    graphHeader.innerHTML = '<i class="fa-solid fa-circle-nodes" aria-hidden="true"></i> Matching Code &amp; Graph Symbols';
                    searchResults.appendChild(graphHeader);

                    const graphGrid = document.createElement('div');
                    graphGrid.className = 'graph-matches-grid';
                    graphMatches.forEach(sym => {
                        const card = document.createElement('div');
                        card.className = 'card graph-match-card';
                        const symLabel = toDisplayText(sym?.label || sym?.qualified_name || sym?.name, 'Symbol');
                        const symKind = toDisplayText(sym?.sym_kind || sym?.file_type || sym?.kind, 'symbol');
                        const sourceFile = toDisplayText(sym?.source_file, '');
                        const sourceLoc = toDisplayText(sym?.source_location, '');
                        card.innerHTML = `
                            <div class="graph-match-header">
                                <span class="graph-match-label">${escapeHTML(symLabel)}</span>
                                <span class="status-tag info">${escapeHTML(symKind)}</span>
                            </div>
                            ${buildProvenancePillsHtml(sym)}
                            <div class="graph-match-meta code-font">
                                ${sourceFile ? `<span><i class="fa-regular fa-file-code" aria-hidden="true"></i> ${escapeHTML(sourceFile)}</span>` : ''}
                                ${sourceLoc ? `<span><i class="fa-solid fa-location-dot" aria-hidden="true"></i> ${escapeHTML(sourceLoc)}</span>` : ''}
                            </div>
                        `;
                        graphGrid.appendChild(card);
                    });
                    searchResults.appendChild(graphGrid);
                }

                const sourceHeader = document.createElement('h3');
                sourceHeader.className = 'subsection-heading';
                sourceHeader.innerHTML = '<i class="fa-solid fa-link" aria-hidden="true"></i> Supporting Memories';
                searchResults.appendChild(sourceHeader);

                renderMemoriesList(data.source_memories || [], searchResults);
            } else {
                const res = await fetch('/memory/search', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        query,
                        user_id: activeUser,
                        limit: 10,
                        author: (currentUser?.value || '').trim(),
                        source_id: sourceId || null,
                        include_shared_docs: includeSharedDocs,
                        relation_depth: relationDepth,
                        working_set_id: wbCtx.workingSetId || null,
                        doc_keys: scopedDocKeys
                    })
                });
                if (!res.ok) throw new Error(await extractErrorMessage(res, 'Failed to perform raw search.'));
                const data = await res.json();

                searchResults.innerHTML = '';
                const scopeBadgeHtml = buildActiveScopeBadgeHtml(data.active_scope);
                if (scopeBadgeHtml) {
                    searchResults.insertAdjacentHTML('beforeend', scopeBadgeHtml);
                }
                const countHeader = document.createElement('h3');
                countHeader.style.marginBottom = '0.5rem';
                const rows = data.results || [];
                countHeader.textContent = `Found ${rows.length} matching memory nodes`;
                searchResults.appendChild(countHeader);

                renderMemoriesList(rows, searchResults);
            }
        } catch (err) {
            const msgLower = String(err.message || '').toLowerCase();
            const isAiHint = msgLower.includes('gemini') || msgLower.includes('openai') || msgLower.includes('ollama') || msgLower.includes('api_key');
            searchResults.innerHTML = `
                <div class="card danger-zone">
                    <h3><i class="fa-solid fa-circle-exclamation" aria-hidden="true"></i> Search Unavailable</h3>
                    <p class="info-text">${escapeHTML(err.message)}${isAiHint ? ' Switch to "Raw Context Retrieval" or configure your AI provider below.' : ''}</p>
                    <div class="action-buttons">
                        <button type="button" class="btn btn-secondary btn-sm" data-open-ai-settings="true">
                            <i class="fa-solid fa-sliders" aria-hidden="true"></i> Open AI &amp; LLM Settings
                        </button>
                    </div>
                </div>`;
        }
    }

    function renderMemoriesList(memories, container) {
        if (!memories || memories.length === 0) {
            const empty = document.createElement('div');
            empty.className = 'empty-state';
            empty.innerHTML = '<p>No memories found matching the query.</p>';
            container.appendChild(empty);
            return;
        }

        memories.forEach(node => {
            const nodeCard = document.createElement('div');
            nodeCard.className = `memory-node-card card ${escapeHTML(node.primary_sector || '')}`;

            const dateStr = node.created_at ? new Date(node.created_at).toLocaleString() : 'Recent';
            let tagsList = [];
            try {
                tagsList = node.tags ? (typeof node.tags === 'string' ? JSON.parse(node.tags) : node.tags) : [];
            } catch (_) {
                tagsList = [];
            }
            const tagsHtml = tagsList && tagsList.length > 0
                ? `<div class="memory-tags-row">${tagsList.map(t => `<span class="tag">${escapeHTML(t)}</span>`).join('')}</div>`
                : '';

            nodeCard.innerHTML = `
                <div class="memory-node-header">
                    <span class="memory-sector-tag">${escapeHTML(node.primary_sector || 'semantic')}</span>
                    <div class="memory-meta">
                        <span><i class="fa-regular fa-clock" aria-hidden="true"></i> ${escapeHTML(dateStr)}</span>
                        <span class="status-tag info">Score: ${round(node.score ?? node.salience, 3)}</span>
                    </div>
                </div>
                ${buildProvenancePillsHtml(node)}
                <div class="memory-content">${escapeHTML(node.content)}</div>
                ${tagsHtml}
            `;
            container.appendChild(nodeCard);
        });
    }

    async function generateDoc() {
        const prompt = (copilotPrompt?.value || '').trim();
        if (!prompt) {
            showToast('Please specify what documentation you want to generate.', 'warning');
            return;
        }

        if (btnGenerateDoc) {
            btnGenerateDoc.disabled = true;
            btnGenerateDoc.innerHTML = '<i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> Generating Document...';
        }
        if (copilotResults) copilotResults.style.display = 'none';

        try {
            const wbCtx = PBWorkbench.getContext();
            const scopedDocKeys = Array.isArray(wbCtx.selectedDocKeys) && wbCtx.selectedDocKeys.length > 0
                ? wbCtx.selectedDocKeys
                : null;
            const res = await fetch('/pm/generate-doc', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    prompt,
                    doc_type: docType ? docType.value : 'status_report',
                    user_id: activeUser,
                    author: (currentUser?.value || '').trim(),
                    working_set_id: wbCtx.workingSetId || null,
                    doc_keys: scopedDocKeys
                })
            });
            if (!res.ok) throw new Error(await extractErrorMessage(res, 'Failed to generate document.'));
            const data = await res.json();

            if (copilotResults) copilotResults.style.display = 'grid';
            const docViewer = generatedDocContent?.closest('.doc-viewer');
            if (docViewer) {
                const existingFallback = docViewer.querySelector('.ai-fallback-banner');
                if (existingFallback) existingFallback.remove();
                const existingProviderBadge = docViewer.querySelector('.doc-provider-tag');
                if (existingProviderBadge) existingProviderBadge.remove();
                const existingScopePill = docViewer.querySelector('.active-scope-pill');
                if (existingScopePill) existingScopePill.remove();

                const scopeBadgeHtml = buildActiveScopeBadgeHtml(data.active_scope);
                if (scopeBadgeHtml && generatedDocContent) {
                    generatedDocContent.insertAdjacentHTML('beforebegin', scopeBadgeHtml);
                }

                const providerLabel = toDisplayText(data.provider_label, '');
                const docHeader = docViewer.querySelector('.doc-header');
                if (docHeader && providerLabel) {
                    const badge = document.createElement('span');
                    badge.className = 'status-tag info doc-provider-tag';
                    badge.textContent = providerLabel;
                    docHeader.insertBefore(badge, btnCopyDoc || null);
                }

                const fallbackReason = toDisplayText(data.fallback_reason, '').trim();
                if (fallbackReason && generatedDocContent) {
                    const banner = document.createElement('div');
                    banner.className = 'ai-fallback-banner';
                    banner.setAttribute('role', 'status');
                    banner.innerHTML = `<i class="fa-solid fa-circle-info" aria-hidden="true"></i><span>Fell back cleanly to Local RAG: ${escapeHTML(fallbackReason)}</span>`;
                    docViewer.insertBefore(banner, generatedDocContent);
                }
            }
            if (generatedDocContent) generatedDocContent.innerHTML = formatMarkdownLike(data.document || '');

            if (docSourcesFeed) {
                docSourcesFeed.innerHTML = '';
                const sources = data.source_memories || [];
                if (sources.length === 0) {
                    docSourcesFeed.innerHTML = '<div class="placeholder-item">No sources used.</div>';
                } else {
                    sources.forEach(src => {
                        const srcItem = document.createElement('div');
                        srcItem.className = 'sector-item';
                        srcItem.style.marginBottom = '0.5rem';
                        srcItem.style.fontSize = '0.8rem';
                        srcItem.style.display = 'block';
                        srcItem.innerHTML = `
                            <div style="font-weight:600; font-size:0.7rem; color:var(--brand); text-transform:uppercase;">${escapeHTML(src.primary_sector || 'memory')}</div>
                            <div>${escapeHTML(String(src.content || '').substring(0, 100))}${String(src.content || '').length > 100 ? '...' : ''}</div>
                        `;
                        docSourcesFeed.appendChild(srcItem);
                    });
                }
            }
        } catch (err) {
            showToast(err.message, 'error');
        } finally {
            if (btnGenerateDoc) {
                btnGenerateDoc.disabled = false;
                btnGenerateDoc.innerHTML = '<i class="fa-solid fa-wand-magic-sparkles" aria-hidden="true"></i> Generate Document';
            }
        }
    }

    async function copyDocToClipboard() {
        const text = generatedDocContent ? generatedDocContent.innerText : '';
        const ok = await copyTextToClipboard(text);
        if (ok) {
            if (btnCopyDoc) {
                const orig = btnCopyDoc.innerHTML;
                btnCopyDoc.innerHTML = '<i class="fa-solid fa-check" aria-hidden="true"></i> Copied!';
                setTimeout(() => {
                    btnCopyDoc.innerHTML = orig;
                }, 2000);
            }
            showToast('Generated Markdown copied to clipboard.', 'success', 2500);
        } else {
            showToast('Copy failed: clipboard unavailable or blocked.', 'error');
        }
    }

    // Dead legacy #mcpTab (Section 14) handlers removed

    // =========================================================================
    // 15. Graph Explorer (Vis.js)
    // =========================================================================
    function updateGraphHudStats(nodeCount, edgeCount) {
        if (!graphHudCount) return;
        graphHudCount.textContent = `${nodeCount} nodes · ${edgeCount} edges`;
    }

    function syncGraphPhysicsButton() {
        if (!btnGraphPhysics) return;
        btnGraphPhysics.classList.toggle('is-active', cgPhysicsEnabled);
        btnGraphPhysics.setAttribute('aria-pressed', cgPhysicsEnabled ? 'true' : 'false');
    }

    function resizeAndFitCodeGraph() {
        if (!cgNetwork) return;
        cgNetwork.setSize('100%', '100%');
        cgNetwork.redraw();
        const nodeIds = cgNodesList.map(n => n.id);
        cgNetwork.fit({
            animation: false,
            nodes: nodeIds.length ? nodeIds : undefined
        });
    }

    function setGraphFullscreen(active) {
        if (!graphLayout) return;
        graphLayout.classList.toggle('is-fullscreen', active);
        if (btnGraphFullscreen) {
            btnGraphFullscreen.setAttribute('aria-pressed', active ? 'true' : 'false');
            const icon = btnGraphFullscreen.querySelector('i');
            const label = btnGraphFullscreen.querySelector('span');
            if (icon) icon.className = active ? 'fa-solid fa-compress' : 'fa-solid fa-expand';
            if (label) label.textContent = active ? 'Exit' : 'Fullscreen';
        }
        requestAnimationFrame(() => {
            resizeAndFitCodeGraph();
        });
    }

    function toggleGraphFullscreen() {
        setGraphFullscreen(!graphLayout?.classList.contains('is-fullscreen'));
    }

    function setupGraphResizeObserver(networkContainer) {
        const targetEl = graphContainer || networkContainer?.parentElement;
        if (typeof ResizeObserver === 'undefined' || !targetEl) return;
        if (cgResizeObserver) cgResizeObserver.disconnect();
        cgResizeObserver = new ResizeObserver(() => {
            if (!cgNetwork) return;
            const cgTab = document.getElementById('codeGraphTab');
            const isFullscreen = graphLayout?.classList.contains('is-fullscreen');
            if (cgTab && !cgTab.classList.contains('active') && !isFullscreen) return;
            if (targetEl.clientWidth === 0 || targetEl.clientHeight === 0) return;
            cgNetwork.setSize('100%', '100%');
            cgNetwork.redraw();
            if (cgResizeTimer) clearTimeout(cgResizeTimer);
            cgResizeTimer = setTimeout(() => {
                if (!cgNetwork) return;
                const nodeIds = cgNodesList.map(n => n.id);
                cgNetwork.fit({
                    animation: false,
                    nodes: nodeIds.length ? nodeIds : undefined
                });
            }, 60);
        });
        cgResizeObserver.observe(targetEl);
    }

    async function loadCodeGraph({ skipUrlSync = false } = {}) {
        if (!graphLoader || !graphEmptyState || !nodeDetailsPanel) return;
        if (!skipUrlSync) {
            syncCurrentRouteUrl({ replace: true });
        }
        graphLoader.style.display = 'flex';
        graphEmptyState.style.display = 'none';
        nodeDetailsPanel.style.display = 'none';

        const q = (cgSearchInput?.value || '').trim();
        const k = cgKindSelect ? cgKindSelect.value : 'class,function,method,file';
        const pId = cgProjectSelect ? cgProjectSelect.value : '';
        const relationDepth = cgRelationDepthSelect ? (parseInt(cgRelationDepthSelect.value, 10) || 0) : 0;

        try {
            const url = `/codegraph/data?project_id=${encodeURIComponent(pId)}&query=${encodeURIComponent(q)}&kinds=${encodeURIComponent(k)}`;
            const res = await fetch(url);
            if (!res.ok) throw new Error(await extractErrorMessage(res, 'Failed to load codegraph data.'));

            const data = await res.json();
            cgNodesList = Array.isArray(data.nodes) ? [...data.nodes] : [];
            cgEdgesList = Array.isArray(data.edges) ? [...data.edges] : [];

            if (relationDepth > 0) {
                const parsed = pId ? parseProjectSourceBranch(pId) : (() => {
                    const ctx = getProjectContext();
                    return { project: ctx.baseProject, source: ctx.sourceId, branch: ctx.branch };
                })();
                const effProj = parsed.project;
                const effBranch = (!parsed.branch || parsed.branch === '%') ? 'main' : parsed.branch;
                const effSrc = parsed.source || null;

                if (effProj && effProj !== 'default') {
                    const relParams = new URLSearchParams({ project_id: effProj });
                    if (effSrc && effSrc !== '__shared__') {
                        relParams.set('source_id', effSrc);
                    }
                    const [hybRes, relRes] = await Promise.allSettled([
                        fetch('/graphify/hybrid-query', {
                            method: 'POST',
                            headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({
                                query: q || '*',
                                project_id: effProj,
                                branch: effBranch,
                                source_id: effSrc,
                                include_shared_docs: true,
                                expand_relations: true,
                                relation_depth: relationDepth,
                                include_memories: false
                            })
                        }),
                        fetch(`/master/relations?${relParams.toString()}`)
                    ]);

                    const nodeMap = new Map();
                    cgNodesList.forEach(n => {
                        if (n && n.id) nodeMap.set(String(n.id), n);
                    });

                    const edgeKeySet = new Set();
                    cgEdgesList.forEach(e => {
                        const s = e.source || e.from || '';
                        const t = e.target || e.to || '';
                        const lbl = e.kind || e.type || e.label || e.relation || '';
                        edgeKeySet.add(`${s}->${t}:${lbl}`);
                    });

                    let relationsList = [];
                    if (relRes.status === 'fulfilled' && relRes.value.ok) {
                        try {
                            const relJson = await relRes.value.json();
                            relationsList = Array.isArray(relJson.relations) ? relJson.relations : [];
                        } catch (_) {
                            relationsList = [];
                        }
                    }

                    if (hybRes.status === 'fulfilled' && hybRes.value.ok) {
                        try {
                            const hybJson = await hybRes.value.json();
                            const hybGraph = hybJson.graph || {};
                            const hybNodes = Array.isArray(hybGraph.nodes) ? hybGraph.nodes : [];
                            const hybEdges = Array.isArray(hybGraph.edges) ? hybGraph.edges : [];
                            if (Array.isArray(hybJson.cross_source_relations) && relationsList.length === 0) {
                                relationsList = hybJson.cross_source_relations;
                            }
                            hybNodes.forEach(hn => {
                                if (!hn || !hn.id) return;
                                const idStr = String(hn.id);
                                if (!nodeMap.has(idStr)) {
                                    const normalized = {
                                        ...hn,
                                        kind: hn.kind || hn.file_type || hn.group || 'code',
                                        name: hn.name || hn.label || idStr,
                                        source_id: hn.source_id || hn.metadata?.source_id || effSrc || '__default__'
                                    };
                                    nodeMap.set(idStr, normalized);
                                    cgNodesList.push(normalized);
                                } else {
                                    const existing = nodeMap.get(idStr);
                                    if (!existing.source_id && (hn.source_id || hn.metadata?.source_id)) {
                                        existing.source_id = hn.source_id || hn.metadata?.source_id;
                                    }
                                }
                            });
                            hybEdges.forEach(he => {
                                const s = he.source || he.from;
                                const t = he.target || he.to;
                                if (!s || !t) return;
                                const isCross = Boolean(he.metadata?.cross_source || he.relation === 'CROSS_SOURCE' || he.kind === 'CROSS_SOURCE');
                                const lbl = he.metadata?.relation_type || he.relation || he.kind || '';
                                const ek = `${s}->${t}:${lbl}`;
                                if (!edgeKeySet.has(ek)) {
                                    edgeKeySet.add(ek);
                                    cgEdgesList.push({
                                        ...he,
                                        isCrossSource: isCross,
                                        driftStatus: he.metadata?.drift_status || he.drift_status || 'active',
                                        relation_type: he.metadata?.relation_type || '',
                                        contract_key: he.metadata?.contract_key || ''
                                    });
                                }
                            });
                        } catch (_) {
                            // Ignore malformed hybrid response
                        }
                    }

                    // Overlay any /master/relations edges whose endpoints match loaded nodes
                    if (relationsList.length > 0 && cgNodesList.length > 0) {
                        const findMatchNodeId = (srcId, nodeId, pathHint) => {
                            if (nodeId && nodeMap.has(String(nodeId))) return String(nodeId);
                            const byPath = pathHint
                                ? cgNodesList.find(n => (n.file_path || n.source_file || '') === pathHint || (n.label || n.name || '') === pathHint)
                                : null;
                            if (byPath) return String(byPath.id);
                            if (srcId) {
                                const bySrc = cgNodesList.find(n => (n.source_id || n.metadata?.source_id || '') === srcId);
                                if (bySrc) return String(bySrc.id);
                            }
                            return null;
                        };
                        relationsList.forEach(rel => {
                            if (!rel || String(rel.status || '').toLowerCase() === 'rejected') return;
                            const fromId = findMatchNodeId(rel.src_source_id, rel.src_node_id, rel.src_file_path);
                            const toId = findMatchNodeId(rel.dst_source_id, rel.dst_node_id, rel.dst_doc_key || rel.dst_file_path);
                            if (!fromId || !toId || fromId === toId) return;
                            const relType = rel.relation_type || 'CROSS_SOURCE';
                            const ek = `${fromId}->${toId}:${relType}`;
                            if (!edgeKeySet.has(ek)) {
                                edgeKeySet.add(ek);
                                cgEdgesList.push({
                                    id: `cross_${rel.id || ek}`,
                                    source: fromId,
                                    target: toId,
                                    kind: 'CROSS_SOURCE',
                                    relation: 'CROSS_SOURCE',
                                    relation_type: relType,
                                    contract_key: rel.contract_key || '',
                                    driftStatus: rel.status || 'active',
                                    isCrossSource: true
                                });
                            }
                        });
                    }
                }
            }

            if (cgNodesList.length === 0) {
                updateGraphHudStats(0, 0);
                graphEmptyState.style.display = 'flex';
                const p = graphEmptyState.querySelector('p');
                if (p) p.textContent = 'No nodes match the filter or search. Try loading again.';
                if (cgNetwork) {
                    cgNetwork.destroy();
                    cgNetwork = null;
                    cgNodesDataSet = null;
                    cgEdgesDataSet = null;
                    cgPreviewMode = false;
                    cgPendingStabilizeHandler = null;
                }
                return;
            }

            renderCodeGraph(cgNodesList, cgEdgesList);
        } catch (err) {
            console.error('CodeGraph Error:', err);
            updateGraphHudStats(0, 0);
            graphEmptyState.style.display = 'flex';
            const p = graphEmptyState.querySelector('p');
            if (p) p.textContent = 'Error loading graph: ' + err.message;
        } finally {
            graphLoader.style.display = 'none';
        }
    }

    function buildCodeGraphVisTheme() {
        const isDark = getRenderedScheme() === 'dark';
        const nodeFontColor = isDark ? '#f1f5f9' : '#0f172a';
        const nodeStrokeColor = isDark ? '#0b1120' : '#ffffff';
        const nodeFontBg = isDark ? 'rgba(15, 23, 42, 0.72)' : 'rgba(255, 255, 255, 0.78)';
        const edgeColor = isDark ? 'rgba(148, 163, 184, 0.45)' : 'rgba(71, 85, 105, 0.35)';
        const edgeFontColor = isDark ? '#94a3b8' : '#475569';
        const brandAccent = isDark ? '#2dd4bf' : '#0f766e';
        const kindColors = {
            class: {
                background: isDark ? '#0f766e' : '#14b8a6',
                border: '#14b8a6',
                highlight: { background: '#14b8a6', border: '#5eead4' },
                hover: { background: '#0d9488', border: '#5eead4' }
            },
            function: {
                background: isDark ? '#0284c7' : '#38bdf8',
                border: '#38bdf8',
                highlight: { background: '#38bdf8', border: '#bae6fd' },
                hover: { background: '#0ea5e9', border: '#bae6fd' }
            },
            method: {
                background: isDark ? '#0284c7' : '#38bdf8',
                border: '#38bdf8',
                highlight: { background: '#38bdf8', border: '#bae6fd' },
                hover: { background: '#0ea5e9', border: '#bae6fd' }
            },
            file: {
                background: isDark ? '#d97706' : '#f59e0b',
                border: '#f59e0b',
                highlight: { background: '#f59e0b', border: '#fcd34d' },
                hover: { background: '#b45309', border: '#fcd34d' }
            },
            section: {
                background: isDark ? '#059669' : '#34d399',
                border: '#34d399',
                highlight: { background: '#34d399', border: '#a7f3d0' },
                hover: { background: '#10b981', border: '#a7f3d0' }
            },
            doc: {
                background: isDark ? '#059669' : '#34d399',
                border: '#34d399',
                highlight: { background: '#34d399', border: '#a7f3d0' },
                hover: { background: '#10b981', border: '#a7f3d0' }
            },
            document: {
                background: isDark ? '#059669' : '#34d399',
                border: '#34d399',
                highlight: { background: '#34d399', border: '#a7f3d0' },
                hover: { background: '#10b981', border: '#a7f3d0' }
            },
            import: { background: '#374151', border: '#9ca3af', highlight: { background: '#4b5563', border: '#d1d5db' } },
            variable: { background: '#78350f', border: '#d97706', highlight: { background: '#92400e', border: '#fbbf24' } },
            server: { background: '#581c87', border: '#a855f7', highlight: { background: '#701a75', border: '#c084fc' } },
            client: { background: '#0369a1', border: '#38bdf8', highlight: { background: '#075985', border: '#7dd3fc' } }
        };
        const defaultColor = { background: '#1f2937', border: '#64748b', highlight: { background: '#334155', border: '#94a3b8' } };
        const kindSizes = {
            class: 24,
            file: 22,
            section: 18,
            doc: 18,
            document: 18,
            function: 16,
            method: 16
        };
        return { nodeFontColor, nodeStrokeColor, nodeFontBg, edgeColor, edgeFontColor, brandAccent, kindColors, defaultColor, kindSizes };
    }

    function mapCodeGraphNodeToVis(n, theme) {
        const nodeKind = String(n.kind || n.group || 'code').toLowerCase();
        const nodeName = n.name || n.label || n.id;
        const nodeSrc = toDisplayText(n.source_id || n.metadata?.source_id, '').trim();
        const colors = theme.kindColors[nodeKind] || theme.defaultColor;
        const isFile = nodeKind === 'file';
        return {
            id: n.id,
            label: nodeName,
            title: `${n.qualified_name || nodeName} (${nodeKind})${nodeSrc ? ` [${nodeSrc}]` : ''}`,
            shape: isFile ? 'box' : 'dot',
            size: theme.kindSizes[nodeKind] || 16,
            borderWidth: 2,
            margin: isFile ? { top: 8, right: 12, bottom: 8, left: 12 } : undefined,
            color: colors,
            font: isFile
                ? {
                    color: '#ffffff',
                    size: 13.5,
                    face: 'IBM Plex Sans',
                    strokeWidth: 2,
                    strokeColor: '#78350f'
                }
                : {
                    color: theme.nodeFontColor,
                    size: 13.5,
                    face: 'IBM Plex Sans',
                    strokeWidth: 3,
                    strokeColor: theme.nodeStrokeColor,
                    background: theme.nodeFontBg
                }
        };
    }

    function mapCodeGraphEdgeToVis(e, theme, idx = 0) {
        const isCross = Boolean(
            e.isCrossSource ||
            e.cross_source ||
            e.metadata?.cross_source ||
            e.kind === 'CROSS_SOURCE' ||
            e.relation === 'CROSS_SOURCE'
        );
        const driftStatus = String(e.driftStatus || e.metadata?.drift_status || e.status || 'active').toLowerCase();
        const isDrifted = driftStatus === 'drifted';
        const crossColor = isDrifted ? '#ef4444' : '#f59e0b';
        const relLabel = isCross
            ? (() => {
                const rt = toDisplayText(e.relation_type || e.metadata?.relation_type || e.relation || e.kind, 'CROSS_SOURCE');
                const ck = toDisplayText(e.contract_key || e.metadata?.contract_key, '').trim();
                return ck ? `${rt} (${ck})` : rt;
            })()
            : (e.kind || e.type || e.label || e.relation || '');
        const fromId = e.source || e.from;
        const toId = e.target || e.to;
        const edgeId = e.id !== undefined && e.id !== null && String(e.id) !== ''
            ? String(e.id)
            : `${fromId}->${toId}:${relLabel || idx}`;
        return {
            id: edgeId,
            from: fromId,
            to: toId,
            label: relLabel,
            arrows: 'to',
            dashes: isCross,
            width: isCross ? 2.2 : 1,
            color: isCross
                ? { color: crossColor, highlight: crossColor, hover: crossColor }
                : { color: theme.edgeColor, highlight: theme.brandAccent, hover: '#10b981' },
            font: { size: 9, color: isCross ? crossColor : theme.edgeFontColor, strokeWidth: 0, face: 'JetBrains Mono' },
            smooth: { type: 'continuous' }
        };
    }

    function buildCodeGraphVisOptions(physicsEnabled = false, stabilizationIterations = 60) {
        return {
            autoResize: false,
            physics: {
                enabled: Boolean(physicsEnabled),
                stabilization: { enabled: true, iterations: stabilizationIterations, updateInterval: 25, fit: true },
                barnesHut: {
                    gravitationalConstant: -5500,
                    centralGravity: 0.16,
                    springLength: 170,
                    springConstant: 0.03,
                    damping: 0.14,
                    avoidOverlap: 0.9
                }
            },
            interaction: {
                hover: true,
                tooltipDelay: 150,
                selectConnectedEdges: true,
                navigationButtons: false
            }
        };
    }

    function attachSilentStabilizationFinalize(network, fitNodes) {
        if (!network) return;
        if (cgPendingStabilizeHandler) {
            network.off('stabilizationIterationsDone', cgPendingStabilizeHandler);
            network.off('stabilized', cgPendingStabilizeHandler);
            cgPendingStabilizeHandler = null;
        }
        let finalized = false;
        const finalize = () => {
            if (finalized || !cgNetwork || cgNetwork !== network) return;
            finalized = true;
            if (cgPendingStabilizeHandler === finalize) {
                cgPendingStabilizeHandler = null;
            }
            cgPhysicsEnabled = false;
            syncGraphPhysicsButton();
            cgNetwork.setOptions({ physics: { enabled: false } });
            cgNetwork.setSize('100%', '100%');
            cgNetwork.redraw();
            cgNetwork.fit({
                animation: false,
                nodes: Array.isArray(fitNodes) && fitNodes.length ? fitNodes : undefined
            });
        };
        cgPendingStabilizeHandler = finalize;
        network.once('stabilizationIterationsDone', finalize);
        network.once('stabilized', finalize);
    }

    function bindCodeGraphNetworkEvents(networkContainer) {
        if (!cgNetwork) return;
        cgNetwork.on('click', (params) => {
            if (params.nodes.length > 0) {
                const nodeId = params.nodes[0];
                const node = cgNodesList.find(n => String(n.id) === String(nodeId));
                if (node) showNodeDetails(node);
            } else if (nodeDetailsPanel) {
                nodeDetailsPanel.style.display = 'none';
            }
        });
        setupGraphResizeObserver(networkContainer);
    }

    function renderCodeGraph(nodes, edges) {
        const networkContainer = document.getElementById('codegraphNetwork');
        if (!networkContainer || typeof vis === 'undefined') return;

        cgPreviewMode = false;
        cgPhysicsEnabled = false;
        cgPendingStabilizeHandler = null;
        updateGraphHudStats(nodes.length, edges.length);
        syncGraphPhysicsButton();

        const theme = buildCodeGraphVisTheme();
        const visNodes = nodes.map(n => mapCodeGraphNodeToVis(n, theme));

        const MAX_VIS_EDGES = 600;
        const cappedEdges = Array.isArray(edges) && edges.length > MAX_VIS_EDGES ? edges.slice(0, MAX_VIS_EDGES) : (edges || []);
        const visEdges = cappedEdges.map((e, idx) => mapCodeGraphEdgeToVis(e, theme, idx));

        cgNodesDataSet = new vis.DataSet(visNodes);
        cgEdgesDataSet = new vis.DataSet(visEdges);
        const visData = { nodes: cgNodesDataSet, edges: cgEdgesDataSet };
        const visNodeIds = visNodes.map(n => n.id);
        const shouldStabilize = visNodes.length > 1;
        const options = buildCodeGraphVisOptions(shouldStabilize, 60);

        if (cgNetwork) {
            cgNetwork.destroy();
        }

        cgNetwork = new vis.Network(networkContainer, visData, options);
        if (shouldStabilize) {
            attachSilentStabilizationFinalize(cgNetwork, visNodeIds);
        } else {
            cgNetwork.setSize('100%', '100%');
            cgNetwork.redraw();
            cgNetwork.fit({
                animation: false,
                nodes: visNodeIds.length ? visNodeIds : undefined
            });
        }

        bindCodeGraphNetworkEvents(networkContainer);
    }

    function applyIncrementalPreview(snapshot) {
        const networkContainer = document.getElementById('codegraphNetwork');
        if (!networkContainer || typeof vis === 'undefined') return;

        const rawNodes = Array.isArray(snapshot?.nodes) ? snapshot.nodes : [];
        const rawEdges = Array.isArray(snapshot?.edges) ? snapshot.edges : [];
        cgNodesList = rawNodes;
        cgEdgesList = rawEdges;
        cgPreviewMode = true;

        if (graphLoader) graphLoader.style.display = 'none';
        if (graphEmptyState) graphEmptyState.style.display = 'none';

        const totalNodes = Number(snapshot?.total_nodes ?? rawNodes.length);
        const totalEdges = Number(snapshot?.total_edges ?? rawEdges.length);
        updateGraphHudStats(totalNodes, totalEdges);

        const theme = buildCodeGraphVisTheme();
        const nodeIdsSeen = new Set();
        const visNodes = [];
        rawNodes.forEach(n => {
            if (!n || n.id === undefined || n.id === null) return;
            const idStr = String(n.id);
            if (nodeIdsSeen.has(idStr)) return;
            nodeIdsSeen.add(idStr);
            visNodes.push(mapCodeGraphNodeToVis(n, theme));
        });

        const edgeIdsSeen = new Set();
        const visEdges = [];
        rawEdges.forEach((e, idx) => {
            if (!e) return;
            const mapped = mapCodeGraphEdgeToVis(e, theme, idx);
            if (!mapped.from || !mapped.to || edgeIdsSeen.has(mapped.id)) return;
            edgeIdsSeen.add(mapped.id);
            visEdges.push(mapped);
        });

        const shouldEnablePhysics = false;
        if (!cgNetwork || !cgNodesDataSet || !cgEdgesDataSet) {
            cgPhysicsEnabled = shouldEnablePhysics;
            cgPendingStabilizeHandler = null;
            syncGraphPhysicsButton();
            cgNodesDataSet = new vis.DataSet(visNodes);
            cgEdgesDataSet = new vis.DataSet(visEdges);
            const shouldStabilize = visNodes.length > 1;
            const options = buildCodeGraphVisOptions(shouldStabilize, 60);
            cgNetwork = new vis.Network(
                networkContainer,
                { nodes: cgNodesDataSet, edges: cgEdgesDataSet },
                options
            );
            if (shouldStabilize) {
                attachSilentStabilizationFinalize(cgNetwork, undefined);
            } else {
                cgNetwork.setSize('100%', '100%');
                cgNetwork.redraw();
                cgNetwork.fit({ animation: false });
            }
            bindCodeGraphNetworkEvents(networkContainer);
            return;
        }

        // Incremental DataSet diff without destroying cgNetwork
        const prevNodeIds = cgNodesDataSet.getIds();
        const prevNodeIdSet = new Set(prevNodeIds.map(id => String(id)));
        const hasNewNodes = visNodes.some(n => !prevNodeIdSet.has(String(n.id)));
        const staleNodeIds = prevNodeIds.filter(id => !nodeIdsSeen.has(String(id)));
        if (staleNodeIds.length > 0) {
            cgNodesDataSet.remove(staleNodeIds);
        }
        if (visNodes.length > 0) {
            cgNodesDataSet.update(visNodes);
        }

        const staleEdgeIds = cgEdgesDataSet.getIds().filter(id => !edgeIdsSeen.has(String(id)));
        if (staleEdgeIds.length > 0) {
            cgEdgesDataSet.remove(staleEdgeIds);
        }
        if (visEdges.length > 0) {
            cgEdgesDataSet.update(visEdges);
        }

        if (!shouldEnablePhysics && cgPhysicsEnabled) {
            cgPhysicsEnabled = false;
            syncGraphPhysicsButton();
            cgNetwork.setOptions({
                physics: {
                    enabled: false,
                    stabilization: { enabled: true, iterations: 60, updateInterval: 25, fit: true }
                }
            });
        }
        if (hasNewNodes && visNodes.length > 1) {
            attachSilentStabilizationFinalize(cgNetwork, undefined);
            cgNetwork.stabilize(60);
        } else {
            cgNetwork.redraw();
        }
    }

    async function finishLivePreviewAndReload({ projectId, sourceId, branch } = {}) {
        cgPreviewMode = false;
        const targetProject = String(projectId || getActiveProjectIdOrFallback() || '').trim();
        const rawSource = String(sourceId || '').trim();
        const targetSource = rawSource === '__default__' ? '' : rawSource;
        const targetBranch = String(branch || 'main').trim() || 'main';

        try {
            await loadProjects();
        } catch (err) {
            console.warn('[CodeGraph] Failed to refresh projects after live build:', err);
        }

        if (targetProject) {
            if (currentProjectSelect) {
                if (!Array.from(currentProjectSelect.options).some(o => o.value === targetProject)) {
                    const optP = document.createElement('option');
                    optP.value = targetProject;
                    optP.textContent = targetProject;
                    currentProjectSelect.appendChild(optP);
                }
                currentProjectSelect.value = targetProject;
                localStorage.setItem('activeProject', targetProject);
            }
            if (typeof updateSourceDropdown === 'function') {
                updateSourceDropdown(targetProject);
            }
            if (currentSourceSelect) {
                if (targetSource && !Array.from(currentSourceSelect.options).some(o => o.value === targetSource)) {
                    const optS = document.createElement('option');
                    optS.value = targetSource;
                    optS.textContent = targetSource;
                    currentSourceSelect.appendChild(optS);
                }
                currentSourceSelect.value = targetSource;
                activeSource = targetSource;
                localStorage.setItem(`source_${targetProject}`, targetSource);
            }
            if (typeof updateBranchDropdown === 'function') {
                updateBranchDropdown(targetProject);
            }
            if (currentBranchSelect) {
                if (!Array.from(currentBranchSelect.options).some(o => o.value === targetBranch)) {
                    const optB = document.createElement('option');
                    optB.value = targetBranch;
                    optB.textContent = targetBranch;
                    currentBranchSelect.appendChild(optB);
                }
                currentBranchSelect.value = targetBranch;
                localStorage.setItem(`branch_${targetProject}`, targetBranch);
            }

            const compositeSpec = targetSource
                ? `${targetProject}@${targetSource}:${targetBranch}`
                : `${targetProject}:${targetBranch}`;
            activeUser = compositeSpec;
            if (cgProjectSelect) {
                if (!Array.from(cgProjectSelect.options).some(o => o.value === compositeSpec)) {
                    const optCg = document.createElement('option');
                    optCg.value = compositeSpec;
                    optCg.textContent = `${compositeSpec} (Server)`;
                    cgProjectSelect.appendChild(optCg);
                }
                cgProjectSelect.value = compositeSpec;
            }
        }

        await loadCodeGraph({ skipUrlSync: true });

        if (cgNodesList.length === 0 && targetProject) {
            try {
                const params = new URLSearchParams({
                    project_id: targetProject,
                    branch: targetBranch,
                    limit: '500'
                });
                if (targetSource) params.set('source_id', targetSource);
                const res = await PBWorkbench.apiFetch(`/graphify/graph?${params.toString()}`);
                if (res.ok) {
                    const data = await res.json();
                    const gNodes = Array.isArray(data?.nodes) ? data.nodes : [];
                    const gEdges = Array.isArray(data?.edges) ? data.edges : [];
                    if (gNodes.length > 0) {
                        cgNodesList = gNodes;
                        cgEdgesList = gEdges;
                        if (graphEmptyState) graphEmptyState.style.display = 'none';
                        renderCodeGraph(cgNodesList, cgEdgesList);
                    }
                }
            } catch (err) {
                console.warn('[CodeGraph] Fallback /graphify/graph reload skipped:', err);
            }
        }
    }

    function syncGraphBuilderButton(mod) {
        const btn = document.getElementById('btnOpenGraphBuilder');
        if (!btn) return;
        const allowed = Boolean(mod && typeof mod.canBuildGraph === 'function' && mod.canBuildGraph(PBWorkbench.getAccount()));
        btn.hidden = !allowed;
        btn.disabled = !allowed;
        if (mod && typeof mod.openSourcePickerModal === 'function' && !btn.dataset.gbBound) {
            btn.dataset.gbBound = '1';
            btn.addEventListener('click', () => mod.openSourcePickerModal());
        }
    }

    async function ensureGraphBuilderLoaded({ refreshHistory = true } = {}) {
        if (PBWorkbench.isPortalOnly()) return null;
        try {
            if (!graphBuilderMod) {
                if (!graphBuilderModPromise) {
                    graphBuilderModPromise = import(`/static/modules/graph_builder.js?v=${PB_MODULE_VERSION}`)
                        .then(mod => {
                            graphBuilderMod = mod;
                            if (typeof mod.initGraphBuilder === 'function') {
                                mod.initGraphBuilder({
                                    getAuthHeaders: () => {
                                        const tok = getStoredToken();
                                        return tok ? { Authorization: `Bearer ${tok}` } : {};
                                    },
                                    apiFetch: (url, opts) => PBWorkbench.apiFetch(url, opts),
                                    getActiveProjectId: () => getActiveProjectIdOrFallback(),
                                    getAccount: () => PBWorkbench.getAccount(),
                                    onPreviewSnapshot: (snapshot) => applyIncrementalPreview(snapshot),
                                    onBuildComplete: (info) => finishLivePreviewAndReload(info),
                                    onToast: (msg, type) => showToast(msg, type)
                                });
                            }
                            syncGraphBuilderButton(mod);
                            return mod;
                        })
                        .catch(err => {
                            graphBuilderModPromise = null;
                            console.warn('[CodeGraph] Failed to load graph_builder module:', err);
                            return null;
                        });
                }
                const loaded = await graphBuilderModPromise;
                return loaded;
            }
            syncGraphBuilderButton(graphBuilderMod);
            if (refreshHistory && typeof graphBuilderMod.refreshBuildHistory === 'function') {
                graphBuilderMod.refreshBuildHistory(getActiveProjectIdOrFallback());
            }
            return graphBuilderMod;
        } catch (err) {
            console.warn('[CodeGraph] Graph builder initialization skipped:', err);
            return null;
        }
    }

    function showNodeDetails(node) {
        if (!nodeDetailsPanel) return;
        if (ndName) ndName.textContent = toDisplayText(node.name || node.label, '');
        if (ndKind) {
            ndKind.textContent = toDisplayText(node.kind, '').toUpperCase();
            ndKind.className = 'status-tag info';
        }
        const nodeSrc = toDisplayText(node.source_id || node.metadata?.source_id, '').trim();
        if (ndSourceRow && ndSourceId) {
            ndSourceRow.style.display = 'flex';
            ndSourceId.textContent = nodeSrc === '__shared__'
                ? 'Shared Docs (__shared__)'
                : (nodeSrc || '__default__');
        }
        if (ndFilePath) ndFilePath.textContent = toDisplayText(node.file_path || node.source_file, '');

        if (node.start_line && node.end_line) {
            if (ndLineRow) ndLineRow.style.display = 'flex';
            if (ndLines) ndLines.textContent = `Lines ${node.start_line} - ${node.end_line}`;
        } else if (ndLineRow) {
            ndLineRow.style.display = 'none';
        }

        if (node.signature) {
            if (ndSignatureRow) ndSignatureRow.style.display = 'flex';
            if (ndSignature) ndSignature.textContent = toDisplayText(node.signature, '');
        } else if (ndSignatureRow) {
            ndSignatureRow.style.display = 'none';
        }

        if (node.docstring) {
            if (ndDocstringRow) ndDocstringRow.style.display = 'flex';
            if (ndDocstring) ndDocstring.textContent = toDisplayText(node.docstring, '');
        } else if (ndDocstringRow) {
            ndDocstringRow.style.display = 'none';
        }

        nodeDetailsPanel.style.display = 'flex';
    }

    // =========================================================================
    // 16. Projects, Databases, Topology Explorer & Branch Diff
    // =========================================================================
    async function fetchMergedTopology() {
        const [topoRes, cgRes] = await Promise.allSettled([
            fetch('/master/topology'),
            fetch('/codegraph/projects')
        ]);

        let legacyProjects = [];
        if (cgRes.status === 'fulfilled' && cgRes.value.ok) {
            try {
                const cgData = await cgRes.value.json();
                legacyProjects = Array.isArray(cgData.projects) ? cgData.projects : [];
            } catch (_) {
                legacyProjects = [];
            }
        } else if (topoRes.status !== 'fulfilled' || !topoRes.value.ok) {
            const failedRes = cgRes.status === 'fulfilled' ? cgRes.value : null;
            throw new Error(failedRes ? await extractErrorMessage(failedRes, 'Failed to fetch projects.') : 'Failed to fetch projects.');
        }

        const legacyByBase = {};
        legacyProjects.forEach(p => {
            const rawId = toDisplayText(p?.id, '').trim();
            if (!rawId) return;
            const colonIdx = rawId.indexOf(':');
            const baseId = colonIdx >= 0 ? rawId.slice(0, colonIdx) : rawId;
            const branchName = colonIdx >= 0 ? rawId.slice(colonIdx + 1) : '';
            if (!legacyByBase[baseId]) {
                legacyByBase[baseId] = {
                    project_id: baseId,
                    name: toDisplayText(p?.name, baseId),
                    description: toDisplayText(p?.description, ''),
                    sync_ip: p?.sync_ip || '',
                    sync_author: p?.sync_author || '',
                    project_path: p?.project_path || '',
                    created_at: p?.created_at || null,
                    updated_at: p?.updated_at || null,
                    branches: new Set()
                };
            }
            if (branchName) {
                legacyByBase[baseId].branches.add(branchName);
            }
            if (!legacyByBase[baseId].sync_ip && p?.sync_ip) legacyByBase[baseId].sync_ip = p.sync_ip;
            if (!legacyByBase[baseId].sync_author && p?.sync_author) legacyByBase[baseId].sync_author = p.sync_author;
            if (!legacyByBase[baseId].project_path && p?.project_path) legacyByBase[baseId].project_path = p.project_path;
            if (!legacyByBase[baseId].description && p?.description) legacyByBase[baseId].description = toDisplayText(p.description, '');
        });

        let topoData = null;
        if (topoRes.status === 'fulfilled' && topoRes.value.ok) {
            try {
                topoData = await topoRes.value.json();
            } catch (_) {
                topoData = null;
            }
        }

        const mergedProjects = [];
        const seenIds = new Set();

        if (topoData && Array.isArray(topoData.projects)) {
            topoData.projects.forEach(tp => {
                const pid = toDisplayText(tp?.project_id || tp?.id, '').trim();
                if (!pid) return;
                seenIds.add(pid);
                const legacy = legacyByBase[pid] || {};
                const rootBranch = toDisplayText(tp?.root_branch, 'main') || 'main';
                const rootSchema = toDisplayText(tp?.root_schema, 'pb_root') || 'pb_root';
                const rawBranches = Array.isArray(tp?.branches) ? tp.branches : [];
                const branchMap = new Map();

                rawBranches.forEach(b => {
                    const bName = toDisplayText(b?.branch_name, '').trim();
                    if (!bName) return;
                    const isRoot = Boolean(b?.is_root || bName === rootBranch);
                    branchMap.set(bName, {
                        branch_name: bName,
                        schema_name: toDisplayText(b?.schema_name, isRoot ? rootSchema : sanitizeBranchSchemaName(bName, rootBranch)),
                        base_branch: toDisplayText(b?.base_branch, rootBranch),
                        is_root: isRoot,
                        has_graph_schema: b?.has_graph_schema !== false,
                        has_doc_schema: b?.has_doc_schema !== false,
                        node_count: Number(b?.node_count ?? 0) || 0,
                        doc_count: Number(b?.doc_count ?? 0) || 0,
                        memory_count: Number(b?.memory_count ?? 0) || 0,
                        updated_at: b?.updated_at ?? null
                    });
                });

                if (legacy.branches) {
                    legacy.branches.forEach(bName => {
                        if (!branchMap.has(bName)) {
                            const isRoot = bName === rootBranch;
                            branchMap.set(bName, {
                                branch_name: bName,
                                schema_name: isRoot ? rootSchema : sanitizeBranchSchemaName(bName, rootBranch),
                                base_branch: rootBranch,
                                is_root: isRoot,
                                has_graph_schema: true,
                                has_doc_schema: true,
                                node_count: 0,
                                doc_count: 0,
                                memory_count: 0,
                                updated_at: legacy.updated_at || null
                            });
                        }
                    });
                }

                if (branchMap.size === 0) {
                    branchMap.set(rootBranch, {
                        branch_name: rootBranch,
                        schema_name: rootSchema,
                        base_branch: rootBranch,
                        is_root: true,
                        has_graph_schema: true,
                        has_doc_schema: true,
                        node_count: 0,
                        doc_count: 0,
                        memory_count: 0,
                        updated_at: legacy.updated_at || null
                    });
                }

                const sortedBranches = Array.from(branchMap.values()).sort((a, b) => {
                    if (a.is_root && !b.is_root) return -1;
                    if (!a.is_root && b.is_root) return 1;
                    return a.branch_name.localeCompare(b.branch_name);
                });

                mergedProjects.push({
                    project_id: pid,
                    name: toDisplayText(tp?.name || legacy.name, pid),
                    description: toDisplayText(tp?.description || legacy.description, ''),
                    db_name: toDisplayText(tp?.db_name, sanitizeProjectDbName(pid)),
                    backend_type: toDisplayText(tp?.backend_type || topoData.backend_type, 'sqlite').toLowerCase(),
                    root_branch: rootBranch,
                    root_schema: rootSchema,
                    branches: sortedBranches,
                    sources: Array.isArray(tp?.sources) ? tp.sources : [],
                    shared_doc_count: Number(tp?.shared_doc_count ?? 0) || 0,
                    relation_count: Number(tp?.relation_count ?? 0) || 0,
                    parent_program: tp?.parent_program ? toDisplayText(tp.parent_program, '') : null,
                    workspace_root_id: tp?.workspace_root_id ? toDisplayText(tp.workspace_root_id, 'primary') : null,
                    workspace_rel_path: tp?.workspace_rel_path ? toDisplayText(tp.workspace_rel_path, '') : null,
                    source_rel_path: tp?.source_rel_path ? toDisplayText(tp.source_rel_path, '') : null,
                    docs_rel_path: tp?.docs_rel_path ? toDisplayText(tp.docs_rel_path, '') : null,
                    strict_fixed_doc_folders: tp?.strict_fixed_doc_folders !== undefined && tp?.strict_fixed_doc_folders !== null
                        ? (Number(tp.strict_fixed_doc_folders) ? 1 : 0)
                        : 1,
                    sync_uploads_to_disk: tp?.sync_uploads_to_disk !== undefined && tp?.sync_uploads_to_disk !== null
                        ? (Number(tp.sync_uploads_to_disk) ? 1 : 0)
                        : 1,
                    workspace_bound: Boolean(tp?.workspace_bound),
                    has_source_dir: Boolean(tp?.has_source_dir ?? tp?.has_source_subdir),
                    has_docs_dir: Boolean(tp?.has_docs_dir ?? tp?.has_docs_subdir),
                    sync_ip: toDisplayText(tp?.sync_ip || legacy.sync_ip, ''),
                    sync_author: toDisplayText(tp?.sync_author || legacy.sync_author, ''),
                    project_path: toDisplayText(tp?.project_path || legacy.project_path, ''),
                    created_at: tp?.created_at || legacy.created_at || null,
                    updated_at: tp?.updated_at || legacy.updated_at || null
                });
            });
        }

        // Include any legacy /codegraph/projects entries not returned by /master/topology
        Object.values(legacyByBase).forEach(legacy => {
            if (seenIds.has(legacy.project_id)) return;
            const rootBranch = 'main';
            const branches = [];
            const branchNames = legacy.branches.size > 0 ? Array.from(legacy.branches) : [rootBranch];
            if (!branchNames.includes(rootBranch)) branchNames.unshift(rootBranch);
            branchNames.forEach(bName => {
                const isRoot = bName === rootBranch;
                branches.push({
                    branch_name: bName,
                    schema_name: isRoot ? 'pb_root' : sanitizeBranchSchemaName(bName, rootBranch),
                    base_branch: rootBranch,
                    is_root: isRoot,
                    has_graph_schema: true,
                    has_doc_schema: true,
                    node_count: 0,
                    doc_count: 0,
                    memory_count: 0,
                    updated_at: legacy.updated_at || null
                });
            });
            mergedProjects.push({
                project_id: legacy.project_id,
                name: legacy.name || legacy.project_id,
                description: legacy.description || '',
                db_name: sanitizeProjectDbName(legacy.project_id),
                backend_type: toDisplayText(topoData?.backend_type, 'sqlite').toLowerCase(),
                root_branch: rootBranch,
                root_schema: 'pb_root',
                branches,
                sources: [],
                shared_doc_count: 0,
                relation_count: 0,
                parent_program: null,
                workspace_root_id: null,
                workspace_rel_path: null,
                source_rel_path: null,
                docs_rel_path: null,
                strict_fixed_doc_folders: 1,
                sync_uploads_to_disk: 1,
                workspace_bound: false,
                has_source_dir: false,
                has_docs_dir: false,
                sync_ip: legacy.sync_ip || '',
                sync_author: legacy.sync_author || '',
                project_path: legacy.project_path || '',
                created_at: legacy.created_at || null,
                updated_at: legacy.updated_at || null
            });
        });

        const backendType = toDisplayText(topoData?.backend_type, mergedProjects[0]?.backend_type || 'sqlite').toLowerCase();
        const totalBranches = mergedProjects.reduce((acc, proj) => acc + proj.branches.length, 0);
        const masterDb = topoData?.master_database || {};
        const mergedTopology = {
            status: toDisplayText(topoData?.status, 'ok'),
            multi_db_enabled: topoData?.multi_db_enabled !== false,
            backend_type: backendType,
            master_database: {
                descriptor: toDisplayText(masterDb.descriptor, backendType === 'postgres' ? 'PostgreSQL Master Control Plane' : 'SQLite Master Control Plane'),
                project_count: Number(masterDb.project_count ?? mergedProjects.length) || 0,
                branch_schema_count: Number(masterDb.branch_schema_count ?? totalBranches) || 0
            },
            projects: mergedProjects,
            legacyProjects
        };

        lastTopologyData = mergedTopology;
        topologyProjectsMap = {};
        mergedProjects.forEach(proj => {
            topologyProjectsMap[proj.project_id] = proj;
        });

        return mergedTopology;
    }

    async function loadProjects() {
        const allowedList = getAllowedProjectsForAccount(currentAccount);
        if (PBWorkbench.isPortalOnly()) {
            const portalAllowed = (allowedList && allowedList.length > 0) ? allowedList : ['default'];
            if (currentProjectSelect) {
                currentProjectSelect.innerHTML = '';
                portalAllowed.forEach(pid => {
                    const opt = document.createElement('option');
                    opt.value = pid;
                    opt.textContent = pid;
                    currentProjectSelect.appendChild(opt);
                });
                const savedProj = localStorage.getItem('activeProject');
                const chosen = portalAllowed.includes(savedProj) ? savedProj : portalAllowed[0];
                currentProjectSelect.value = chosen;
                localStorage.setItem('activeProject', chosen);
            }
            recalculateActiveUser({ skipHistorySync: true });
            return;
        }
        try {
            const topology = await fetchMergedTopology();
            const projects = topology.legacyProjects || [];

            projectGroups = {};
            topology.projects.forEach(proj => {
                if (allowedList !== null && !allowedList.includes(proj.project_id)) {
                    return;
                }
                const branchSet = new Set();
                proj.branches.forEach(b => {
                    if (b.branch_name) branchSet.add(b.branch_name);
                });
                projectGroups[proj.project_id] = {
                    id: proj.project_id,
                    name: proj.name || proj.project_id,
                    branches: branchSet,
                    sources: Array.isArray(proj.sources) ? proj.sources : [],
                    shared_doc_count: Number(proj.shared_doc_count ?? 0) || 0,
                    relation_count: Number(proj.relation_count ?? 0) || 0,
                    sync_ip: proj.sync_ip,
                    sync_author: proj.sync_author,
                    project_path: proj.project_path,
                    db_name: proj.db_name,
                    backend_type: proj.backend_type
                };
            });

            if (cgProjectSelect) {
                const currentVal = cgProjectSelect.value;
                cgProjectSelect.innerHTML = '<option value="">Local Codegraph (Default)</option>';
                Object.values(projectGroups).forEach(group => {
                    const authorStr = group.sync_author ? ` by ${group.sync_author}` : '';
                    const ipSuffix = (group.sync_ip || group.sync_author) ? ` (${group.sync_ip || ''}${authorStr})` : '';
                    if (group.branches.size > 0) {
                        const optAll = document.createElement('option');
                        optAll.value = `${group.id}:%`;
                        optAll.textContent = `${group.name} (All Branches)${ipSuffix} (Server)`;
                        cgProjectSelect.appendChild(optAll);

                        group.branches.forEach(branch => {
                            const opt = document.createElement('option');
                            opt.value = `${group.id}:${branch}`;
                            opt.textContent = `${group.name}:${branch}${ipSuffix} (Server)`;
                            cgProjectSelect.appendChild(opt);
                        });
                    } else {
                        const opt = document.createElement('option');
                        opt.value = group.id;
                        opt.textContent = `${group.name}${ipSuffix} (Server)`;
                        cgProjectSelect.appendChild(opt);
                    }
                });
                if (currentVal && Array.from(cgProjectSelect.options).some(o => o.value === currentVal)) {
                    cgProjectSelect.value = currentVal;
                }
            }

            if (currentProjectSelect) {
                const currentGlobalVal = currentProjectSelect.value;
                currentProjectSelect.innerHTML = '';
                const addedProjIds = new Set();
                const includeDefault = allowedList === null || allowedList.includes('default');
                if (includeDefault) {
                    const optDefault = document.createElement('option');
                    optDefault.value = 'default';
                    optDefault.textContent = 'default';
                    currentProjectSelect.appendChild(optDefault);
                    addedProjIds.add('default');
                }
                Object.values(projectGroups).forEach(group => {
                    if (allowedList !== null && !allowedList.includes(group.id)) return;
                    if (addedProjIds.has(group.id)) return;
                    const optGlobal = document.createElement('option');
                    optGlobal.value = group.id;
                    const authorStr = group.sync_author ? ` by ${group.sync_author}` : '';
                    const ipSuffix = (group.sync_ip || group.sync_author) ? ` (${group.sync_ip || ''}${authorStr})` : '';
                    optGlobal.textContent = `${group.id}${ipSuffix}`;
                    currentProjectSelect.appendChild(optGlobal);
                    addedProjIds.add(group.id);
                });
                // Guarantee every explicitly allowed project ID exists even if /master/topology omitted it
                if (allowedList !== null) {
                    allowedList.forEach(pid => {
                        if (!addedProjIds.has(pid)) {
                            const optAllowed = document.createElement('option');
                            optAllowed.value = pid;
                            optAllowed.textContent = pid;
                            currentProjectSelect.appendChild(optAllowed);
                            addedProjIds.add(pid);
                        }
                    });
                }
                const fallbackProject = (allowedList && allowedList.length > 0) ? allowedList[0] : 'default';
                const urlParams = new URLSearchParams(window.location.search);
                const rawUrlProject = (urlParams.get('project') || '').trim();
                const urlProject = (rawUrlProject && (allowedList === null || allowedList.includes(rawUrlProject)))
                    ? rawUrlProject
                    : '';
                const hasUrlSource = urlParams.has('source');
                const rawUrlSource = (urlParams.get('source') || '').trim();
                const urlSource = rawUrlSource === '*' ? '' : rawUrlSource;
                const rawUrlBranch = (urlParams.get('branch') || '').trim();
                const urlBranch = rawUrlBranch === 'all' ? '%' : rawUrlBranch;
                const rawSavedProject = (localStorage.getItem('activeProject') || '').trim();
                const savedProject = (rawSavedProject && (allowedList === null || allowedList.includes(rawSavedProject)))
                    ? rawSavedProject
                    : '';
                const safeCurrentVal = (currentGlobalVal && (allowedList === null || allowedList.includes(currentGlobalVal)))
                    ? currentGlobalVal
                    : '';
                const projectToRestore = urlProject || savedProject || safeCurrentVal || fallbackProject;
                if (urlProject && !Array.from(currentProjectSelect.options).some(o => o.value === urlProject)) {
                    const optUrlProj = document.createElement('option');
                    optUrlProj.value = urlProject;
                    optUrlProj.textContent = urlProject;
                    currentProjectSelect.appendChild(optUrlProj);
                }
                if (projectToRestore && Array.from(currentProjectSelect.options).some(o => o.value === projectToRestore)) {
                    currentProjectSelect.value = projectToRestore;
                } else {
                    currentProjectSelect.value = fallbackProject;
                }
                if (currentProjectSelect.value) {
                    localStorage.setItem('activeProject', currentProjectSelect.value);
                }
                updateSourceDropdown(currentProjectSelect.value);
                if (hasUrlSource && currentSourceSelect) {
                    if (urlSource && !Array.from(currentSourceSelect.options).some(o => o.value === urlSource)) {
                        const optUrlSrc = document.createElement('option');
                        optUrlSrc.value = urlSource;
                        optUrlSrc.textContent = urlSource;
                        currentSourceSelect.appendChild(optUrlSrc);
                    }
                    currentSourceSelect.value = urlSource;
                    activeSource = urlSource;
                    localStorage.setItem(`source_${currentProjectSelect.value}`, urlSource);
                }
                updateBranchDropdown(currentProjectSelect.value);
                if (urlBranch && currentBranchSelect) {
                    if (!Array.from(currentBranchSelect.options).some(o => o.value === urlBranch)) {
                        if (branchSelectorContainer) branchSelectorContainer.style.display = 'flex';
                        const optUrlBranch = document.createElement('option');
                        optUrlBranch.value = urlBranch;
                        optUrlBranch.textContent = urlBranch;
                        currentBranchSelect.appendChild(optUrlBranch);
                    }
                    currentBranchSelect.value = urlBranch;
                    localStorage.setItem(`branch_${currentProjectSelect.value}`, urlBranch);
                }
                recalculateActiveUser({ skipHistorySync: true });
                if (cgProjectSelect) {
                    const desiredCg = activeUser === 'default' ? '' : activeUser;
                    if (desiredCg && !Array.from(cgProjectSelect.options).some(o => o.value === desiredCg)) {
                        const optCg = document.createElement('option');
                        optCg.value = desiredCg;
                        optCg.textContent = desiredCg;
                        cgProjectSelect.appendChild(optCg);
                    }
                    cgProjectSelect.value = desiredCg;
                }
                refreshAllRouteLinks();
            } else {
                updateActiveTenantStorageHint();
            }

            if (diffBaseProject && diffTargetProject) {
                const currentBaseVal = diffBaseProject.value;
                const currentTargetVal = diffTargetProject.value;
                diffBaseProject.innerHTML = '<option value="">Select Base Project...</option>';
                diffTargetProject.innerHTML = '<option value="">Select Target Project...</option>';
                const diffCandidates = [];
                const seenDiffIds = new Set();
                projects.forEach(p => {
                    if (!p?.id || seenDiffIds.has(p.id)) return;
                    const baseId = parseProjectSourceBranch(p.id).project;
                    if (allowedList !== null && !allowedList.includes(baseId)) return;
                    seenDiffIds.add(p.id);
                    diffCandidates.push(p);
                });
                topology.projects.forEach(proj => {
                    if (allowedList !== null && !allowedList.includes(proj.project_id)) return;
                    proj.branches.forEach(b => {
                        const scopedId = `${proj.project_id}:${b.branch_name}`;
                        if (!seenDiffIds.has(scopedId)) {
                            seenDiffIds.add(scopedId);
                            diffCandidates.push({ id: scopedId, sync_author: proj.sync_author, sync_ip: proj.sync_ip });
                        }
                    });
                });
                diffCandidates.forEach(p => {
                    const authorStr = p.sync_author ? ` by ${p.sync_author}` : '';
                    const ipSuffix = (p.sync_ip || p.sync_author) ? ` (${p.sync_ip || ''}${authorStr})` : '';

                    const optBase = document.createElement('option');
                    optBase.value = p.id;
                    optBase.textContent = `${p.id}${ipSuffix}`;
                    diffBaseProject.appendChild(optBase);

                    const optTarget = document.createElement('option');
                    optTarget.value = p.id;
                    optTarget.textContent = `${p.id}${ipSuffix}`;
                    diffTargetProject.appendChild(optTarget);
                });
                if (currentBaseVal && Array.from(diffBaseProject.options).some(o => o.value === currentBaseVal)) {
                    diffBaseProject.value = currentBaseVal;
                }
                if (currentTargetVal && Array.from(diffTargetProject.options).some(o => o.value === currentTargetVal)) {
                    diffTargetProject.value = currentTargetVal;
                }
            }

            syncActiveProjectOnServer();
            loadStats();
            loadMemories();
        } catch (err) {
            console.error('Failed to load projects:', err);
            enforceAllowedProjectSelection(currentAccount);
        }
    }

    function formatCodeNodeInfo(rawNode) {
        const node = rawNode || {};
        const meta = safeParseJSON(node.metadata);
        const title = node.qualified_name || node.name || node.label || meta.qualified_name || meta.name || node.id || 'Unknown symbol';
        const kind = node.kind || meta.kind || node.file_type || 'symbol';
        const filePath = node.file_path || node.source_file || meta.file_path || '';
        const location = node.source_location || (
            node.start_line != null
                ? (node.end_line != null ? `L${node.start_line}-${node.end_line}` : `L${node.start_line}`)
                : ''
        );
        const sub = [String(kind).toUpperCase(), filePath, location].filter(Boolean).join(' • ');
        return { title, kind, filePath, location, sub, meta };
    }

    function buildCodeDiffDetailHtml(mod) {
        const afterNode = mod?.after || mod?.node || mod || {};
        const beforeNode = mod?.before || mod?.base || null;
        const fields = ['label', 'file_type', 'source_file', 'source_location', 'community', 'signature', 'docstring', 'start_line', 'end_line', 'metadata'];

        const diffs = [];
        if (beforeNode) {
            for (const field of fields) {
                const oldVal = beforeNode[field];
                const newVal = afterNode[field];
                const oldStr = oldVal === undefined || oldVal === null ? '' : (typeof oldVal === 'object' ? JSON.stringify(oldVal) : String(oldVal));
                const newStr = newVal === undefined || newVal === null ? '' : (typeof newVal === 'object' ? JSON.stringify(newVal) : String(newVal));
                if (oldStr !== newStr) {
                    diffs.push({ field, oldStr, newStr });
                }
            }
        }

        const changes = (Array.isArray(mod?.changes) && mod.changes.length > 0)
            ? mod.changes
            : diffs.map(d => d.field);

        const parts = [];
        if (changes.length > 0) {
            parts.push(`<div class="diff-item-detail">Changed: ${escapeHTML(changes.join(', '))}</div>`);
        }
        if (diffs.length > 0) {
            const diffLines = diffs.map(d => `
                <div style="margin-top: 4px;">
                    <span style="font-weight: 600; color: var(--text-muted);">${escapeHTML(d.field)}:</span>
                    <div style="font-size: 11px; color: var(--danger); text-decoration: line-through; white-space: pre-wrap; font-family: var(--font-mono);">${escapeHTML(d.oldStr || '(empty)')}</div>
                    <div style="font-size: 11px; color: var(--success); white-space: pre-wrap; font-family: var(--font-mono);">${escapeHTML(d.newStr || '(empty)')}</div>
                </div>
            `).join('');
            parts.push(`<div class="diff-item-detail">${diffLines}</div>`);
        }
        return parts.join('');
    }

    function getMemoryDiffTitle(memObj, fallbackMeta) {
        const meta = safeParseJSON(memObj?.meta ?? fallbackMeta);
        const filePath = memObj?.file_path || meta.file_path;
        const secIdx = memObj?.section_index ?? meta.section_index ?? 0;
        return filePath ? `${filePath} (sec ${secIdx})` : (memObj?.title || memObj?.primary_sector || memObj?.id || 'Memory');
    }

    const DIFF_PAGE_SIZE = 80;

    function renderPaginatedDiffList(containerEl, items, renderItemFn, emptyMessage, pageSize = DIFF_PAGE_SIZE) {
        if (!containerEl) return;
        containerEl.innerHTML = '';
        if (!Array.isArray(items) || items.length === 0) {
            containerEl.innerHTML = `<div class="empty-placeholder">${escapeHTML(emptyMessage)}</div>`;
            return;
        }

        let renderedCount = 0;

        const appendNextBatch = (existingBtnWrap) => {
            if (existingBtnWrap && existingBtnWrap.parentNode === containerEl) {
                existingBtnWrap.remove();
            }
            const nextEnd = Math.min(renderedCount + pageSize, items.length);
            const frag = document.createDocumentFragment();
            for (let i = renderedCount; i < nextEnd; i++) {
                const el = renderItemFn(items[i]);
                if (el) frag.appendChild(el);
            }
            renderedCount = nextEnd;
            containerEl.appendChild(frag);

            if (renderedCount < items.length) {
                const btnWrap = document.createElement('div');
                btnWrap.style.cssText = 'display:flex; justify-content:center; padding:12px 0;';
                const btn = document.createElement('button');
                btn.type = 'button';
                btn.className = 'btn btn-secondary btn-sm';
                btn.textContent = `Load more changes (showing ${renderedCount} of ${items.length})`;
                btn.addEventListener('click', () => appendNextBatch(btnWrap));
                btnWrap.appendChild(btn);
                containerEl.appendChild(btnWrap);
            }
        };

        appendNextBatch(null);
    }

    function createCodeDiffItemElement(entry) {
        const { changeType, payload } = entry;
        const el = document.createElement('div');
        el.className = 'diff-item';
        if (changeType === 'modified') {
            const targetNode = payload?.after || payload?.node || payload || {};
            const info = formatCodeNodeInfo(targetNode);
            const detailHtml = buildCodeDiffDetailHtml(payload);
            el.innerHTML = `
                <div class="diff-item-header">
                    <span class="diff-item-title">${escapeHTML(info.title)}</span>
                    <span class="diff-change-badge modified">Modified</span>
                </div>
                <div class="diff-item-sub">${escapeHTML(info.sub)}</div>
                ${detailHtml}
            `;
        } else {
            const info = formatCodeNodeInfo(payload);
            const badgeLabel = changeType === 'added' ? 'Added' : 'Deleted';
            el.innerHTML = `
                <div class="diff-item-header">
                    <span class="diff-item-title">${escapeHTML(info.title)}</span>
                    <span class="diff-change-badge ${changeType}">${badgeLabel}</span>
                </div>
                <div class="diff-item-sub">${escapeHTML(info.sub)}</div>
            `;
        }
        return el;
    }

    function createMemoryDiffItemElement(entry) {
        const { changeType, payload } = entry;
        const el = document.createElement('div');
        el.className = 'diff-item';
        if (changeType === 'modified') {
            const baseMem = payload?.base || payload?.before || {};
            const targetMem = payload?.target || payload?.after || payload?.node || payload || {};
            const title = getMemoryDiffTitle(
                {
                    ...targetMem,
                    file_path: payload?.file_path || targetMem.file_path,
                    section_index: payload?.section_index ?? targetMem.section_index
                },
                baseMem.meta
            );
            const oldContent = baseMem.content ?? payload?.old_content ?? payload?.before_content ?? '';
            const newContent = targetMem.content ?? payload?.new_content ?? payload?.after_content ?? payload?.content ?? '';
            el.innerHTML = `
                <div class="diff-item-header">
                    <span class="diff-item-title">${escapeHTML(title)}</span>
                    <span class="diff-change-badge modified">Modified</span>
                </div>
                <div class="diff-item-sub">
                    <div style="font-size:11px; color:var(--danger); text-decoration:line-through; margin-bottom:4px; max-height:100px; overflow-y:auto;">
                        <pre style="margin:0; font-family:var(--font-mono); white-space:pre-wrap;">${escapeHTML(oldContent)}</pre>
                    </div>
                    <div style="font-size:11px; color:var(--success); max-height:100px; overflow-y:auto;">
                        <pre style="margin:0; font-family:var(--font-mono); white-space:pre-wrap;">${escapeHTML(newContent)}</pre>
                    </div>
                </div>
            `;
        } else {
            const title = getMemoryDiffTitle(payload);
            const content = changeType === 'added'
                ? (payload?.content ?? payload?.text ?? payload?.new_content ?? '')
                : (payload?.content ?? payload?.text ?? payload?.old_content ?? payload?.before_content ?? '');
            const badgeLabel = changeType === 'added' ? 'Added' : 'Deleted';
            el.innerHTML = `
                <div class="diff-item-header">
                    <span class="diff-item-title">${escapeHTML(title)}</span>
                    <span class="diff-change-badge ${changeType}">${badgeLabel}</span>
                </div>
                <div class="diff-item-sub"><pre style="margin:0; font-family:var(--font-mono); white-space:pre-wrap; font-size:11px; max-height:150px; overflow-y:auto;">${escapeHTML(content)}</pre></div>
            `;
        }
        return el;
    }

    async function compareVersions({ skipUrlSync = false } = {}) {
        const base = diffBaseProject ? diffBaseProject.value : '';
        const target = diffTargetProject ? diffTargetProject.value : '';
        if (!base || !target) {
            showToast('Please select both base and target versions.', 'warning');
            return;
        }
        if (!skipUrlSync) {
            syncCurrentRouteUrl({ replace: true });
        }

        if (btnCompareVersions) {
            btnCompareVersions.disabled = true;
            btnCompareVersions.innerHTML = '<i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> Comparing...';
        }
        if (diffResultsArea) diffResultsArea.style.display = 'none';

        try {
            const res = await fetch(`/codegraph/diff?base_project_id=${encodeURIComponent(base)}&target_project_id=${encodeURIComponent(target)}`);
            if (!res.ok) throw new Error(await extractErrorMessage(res, 'Failed to fetch project diff data'));
            const diffData = await res.json();

            const addedCg = Array.isArray(diffData.added) ? diffData.added : [];
            const deletedCg = Array.isArray(diffData.deleted) ? diffData.deleted : [];
            const modifiedCg = Array.isArray(diffData.modified) ? diffData.modified : [];

            if (diffCountAdded) diffCountAdded.textContent = addedCg.length;
            if (diffCountDeleted) diffCountDeleted.textContent = deletedCg.length;
            if (diffCountModified) diffCountModified.textContent = modifiedCg.length;

            if (diffCgList) {
                const cgEntries = [
                    ...addedCg.map(payload => ({ changeType: 'added', payload })),
                    ...deletedCg.map(payload => ({ changeType: 'deleted', payload })),
                    ...modifiedCg.map(payload => ({ changeType: 'modified', payload }))
                ];
                renderPaginatedDiffList(diffCgList, cgEntries, createCodeDiffItemElement, 'No codebase changes.');
            }

            const memsDiffRes = await fetch(`/memory/diff?base_project_id=${encodeURIComponent(base)}&target_project_id=${encodeURIComponent(target)}`);
            if (!memsDiffRes.ok) throw new Error(await extractErrorMessage(memsDiffRes, 'Failed to fetch memory diff data'));
            const memsDiffData = await memsDiffRes.json();

            const addedMems = Array.isArray(memsDiffData.added) ? memsDiffData.added : [];
            const deletedMems = Array.isArray(memsDiffData.deleted) ? memsDiffData.deleted : [];
            const modifiedMems = Array.isArray(memsDiffData.modified) ? memsDiffData.modified : [];

            const memCountAdded = document.getElementById('memCountAdded');
            const memCountDeleted = document.getElementById('memCountDeleted');
            const memCountModified = document.getElementById('memCountModified');
            if (memCountAdded) memCountAdded.textContent = addedMems.length;
            if (memCountDeleted) memCountDeleted.textContent = deletedMems.length;
            if (memCountModified) memCountModified.textContent = modifiedMems.length;

            if (diffOmList) {
                const memEntries = [
                    ...addedMems.map(payload => ({ changeType: 'added', payload })),
                    ...deletedMems.map(payload => ({ changeType: 'deleted', payload })),
                    ...modifiedMems.map(payload => ({ changeType: 'modified', payload }))
                ];
                renderPaginatedDiffList(diffOmList, memEntries, createMemoryDiffItemElement, 'No memory changes.');
            }

            if (diffResultsArea) diffResultsArea.style.display = 'block';
        } catch (err) {
            showToast('Error running comparison: ' + err.message, 'error');
        } finally {
            if (btnCompareVersions) {
                btnCompareVersions.disabled = false;
                btnCompareVersions.innerHTML = '<i class="fa-solid fa-arrow-right-arrow-left" aria-hidden="true"></i> Run Comparison';
            }
        }
    }

    function renderTopologySummary(topology) {
        const backendType = toDisplayText(topology?.backend_type, 'sqlite').toLowerCase();
        const masterDb = topology?.master_database || {};
        const projects = Array.isArray(topology?.projects) ? topology.projects : [];
        const totalBranches = projects.reduce((sum, p) => sum + (Array.isArray(p.branches) ? p.branches.length : 0), 0);

        if (topoMasterDb) {
            topoMasterDb.textContent = backendType === 'postgres'
                ? 'PostgreSQL Control Plane'
                : 'SQLite Control Plane';
        }
        if (topoMasterMeta) {
            const descriptor = toDisplayText(masterDb.descriptor, '');
            const modeLabel = topology?.multi_db_enabled === false ? 'Single-DB Mode' : '3-Tier Multi-DB Active';
            topoMasterMeta.textContent = descriptor ? `${descriptor} · ${modeLabel}` : modeLabel;
        }
        if (topoProjectDbCount) {
            topoProjectDbCount.textContent = String(masterDb.project_count ?? projects.length);
        }
        if (topoBranchSchemaCount) {
            topoBranchSchemaCount.textContent = String(masterDb.branch_schema_count ?? totalBranches);
        }
    }

    function switchWorkspaceContext(projectId, branchName, sourceId = null) {
        const targetProj = (projectId || '').trim() || 'default';
        const targetBranch = (branchName || '').trim();
        localStorage.setItem('activeProject', targetProj);
        if (sourceId !== null && sourceId !== undefined) {
            const cleanSrc = String(sourceId).trim();
            localStorage.setItem(`source_${targetProj}`, cleanSrc === '*' ? '' : cleanSrc);
        }
        if (targetBranch) {
            localStorage.setItem(`branch_${targetProj}`, targetBranch);
        }
        if (currentProjectSelect) {
            if (!Array.from(currentProjectSelect.options).some(o => o.value === targetProj)) {
                const opt = document.createElement('option');
                opt.value = targetProj;
                opt.textContent = targetProj;
                currentProjectSelect.appendChild(opt);
            }
            currentProjectSelect.value = targetProj;
            updateSourceDropdown(targetProj);
            if (currentSourceSelect && sourceId !== null && sourceId !== undefined) {
                const cleanSrc = String(sourceId).trim();
                const effSrc = cleanSrc === '*' ? '' : cleanSrc;
                if (effSrc && !Array.from(currentSourceSelect.options).some(o => o.value === effSrc)) {
                    const optS = document.createElement('option');
                    optS.value = effSrc;
                    optS.textContent = effSrc;
                    currentSourceSelect.appendChild(optS);
                }
                currentSourceSelect.value = effSrc;
                activeSource = effSrc;
            }
            updateBranchDropdown(targetProj);
            if (currentBranchSelect && targetBranch) {
                if (!Array.from(currentBranchSelect.options).some(o => o.value === targetBranch)) {
                    const optB = document.createElement('option');
                    optB.value = targetBranch;
                    optB.textContent = targetBranch;
                    currentBranchSelect.appendChild(optB);
                }
                currentBranchSelect.value = targetBranch;
            }
        }
        recalculateActiveUser({ skipHistorySync: true });
        onWorkspaceContextChanged();
        showToast(
            targetBranch
                ? `Switched workspace to ${targetProj} (${targetBranch}).`
                : `Switched workspace to ${targetProj}.`,
            'success',
            2800
        );
    }

    async function dropBranchSchema(projectId, branchName, schemaName) {
        const ok = await confirmAction({
            title: 'Drop Branch Schema',
            message: `Are you sure you want to drop branch '${branchName}' (schema '${schemaName}') in project '${projectId}'? This removes all Graph, Document, and Memory data in that schema.`,
            confirmLabel: 'Drop Schema',
            danger: true
        });
        if (!ok) return;

        try {
            const res = await fetch(
                `/master/projects/${encodeURIComponent(projectId)}/branches/${encodeURIComponent(branchName)}`,
                { method: 'DELETE' }
            );
            if (!res.ok) throw new Error(await extractErrorMessage(res, 'Failed to drop branch schema'));
            showToast(`Dropped branch schema '${branchName}' (${schemaName}).`, 'success');
            if (localStorage.getItem(`branch_${projectId}`) === branchName) {
                localStorage.setItem(`branch_${projectId}`, '%');
            }
            await loadProjects();
            await loadProjectsList();
        } catch (err) {
            showToast('Error dropping branch schema: ' + err.message, 'error');
        }
    }

    async function loadProjectsList() {
        const listContainer = document.getElementById('projectRegistryList');
        if (!listContainer) return;

        listContainer.innerHTML = '<div class="loader"><i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> Loading topology...</div>';
        try {
            const topology = await fetchMergedTopology();
            renderTopologySummary(topology);
            updateActiveTenantStorageHint();

            const projects = topology.projects || [];
            const isAdmin = userRole === 'admin';
            const isReader = isEffectiveProjectReader();

            listContainer.innerHTML = '';
            if (projects.length === 0) {
                listContainer.innerHTML = '<div class="placeholder-item">No project databases provisioned yet.</div>';
                return;
            }

            const serverOrigin = window.location.origin;

            projects.forEach(p => {
                const card = document.createElement('article');
                card.className = 'project-topo-card';

                const backend = toDisplayText(p.backend_type, 'sqlite').toLowerCase();
                const backendPillClass = backend === 'postgres' ? 'postgres' : 'sqlite';
                const backendPillLabel = backend === 'postgres' ? 'POSTGRES DB' : 'SQLITE DB';
                const rootBranch = toDisplayText(p.root_branch, 'main') || 'main';
                const branches = Array.isArray(p.branches) ? p.branches : [];
                const activeBranchForCli = branches[0]?.branch_name || rootBranch;
                const graphifySyncCmd = `projectbrain graphify-sync ${p.project_id} ${serverOrigin} . ${activeBranchForCli}`;
                const lastSync = formatEpochTimestamp(p.updated_at, 'N/A');

                const branchRowsHtml = branches.map(b => {
                    const isRoot = Boolean(b.is_root || b.branch_name === rootBranch);
                    const rootTagHtml = isRoot ? '<span class="root-tag">ROOT</span>' : '';
                    const graphCapHtml = `<span class="cap-badge ${b.has_graph_schema !== false ? 'active' : 'inactive'}">Graph</span>`;
                    const docCapHtml = `<span class="cap-badge ${b.has_doc_schema !== false ? 'active' : 'inactive'}">Docs &amp; Memory</span>`;
                    const dropBtnHtml = (!isRoot && !isReader)
                        ? `<button type="button" class="btn btn-danger btn-sm btn-drop-branch-schema" data-project="${escapeHTML(p.project_id)}" data-branch="${escapeHTML(b.branch_name)}" data-schema="${escapeHTML(b.schema_name)}">
                                <i class="fa-solid fa-trash-can" aria-hidden="true"></i> Drop Schema
                           </button>`
                        : '';
                    return `
                        <tr>
                            <td>
                                <div class="branch-cell">
                                    <code class="code-font">${escapeHTML(b.branch_name)}</code>
                                    ${rootTagHtml}
                                </div>
                            </td>
                            <td><code class="code-font">SCHEMA: ${escapeHTML(b.schema_name)}</code></td>
                            <td>
                                <div class="cap-badges">
                                    ${graphCapHtml}
                                    ${docCapHtml}
                                </div>
                            </td>
                            <td>
                                <div class="schema-counts mono-num">
                                    <span>Nodes: <strong>${escapeHTML(b.node_count ?? 0)}</strong></span>
                                    <span>Docs: <strong>${escapeHTML(b.doc_count ?? 0)}</strong></span>
                                    <span>Memories: <strong>${escapeHTML(b.memory_count ?? 0)}</strong></span>
                                </div>
                            </td>
                            <td>
                                <div class="branch-actions-cell">
                                    <button type="button" class="btn btn-secondary btn-sm btn-switch-branch-schema" data-project="${escapeHTML(p.project_id)}" data-branch="${escapeHTML(b.branch_name)}">
                                        <i class="fa-solid fa-arrow-right-to-bracket" aria-hidden="true"></i> Switch Here
                                    </button>
                                    ${dropBtnHtml}
                                </div>
                            </td>
                        </tr>
                    `;
                }).join('');

                const newBranchBtnHtml = !isReader
                    ? `<button type="button" class="btn btn-secondary btn-sm btn-new-branch-schema">
                            <i class="fa-solid fa-code-branch" aria-hidden="true"></i> + New Branch Schema
                       </button>`
                    : '';
                const dropProjectBtnHtml = !isReader
                    ? `<button type="button" class="btn btn-danger btn-sm btn-drop-project-db">
                            <i class="fa-solid fa-trash-can" aria-hidden="true"></i> Drop Project DB
                       </button>`
                    : '';

                const metaGridHtml = (isAdmin && (p.project_path || p.sync_author || p.sync_ip || p.updated_at))
                    ? `
                        <div class="hardware-summary-grid project-topo-meta">
                            <div class="telemetry-kv">
                                <span class="telemetry-k">Workspace Path</span>
                                <span class="telemetry-v mono-num">${escapeHTML(p.project_path || 'Not synced yet')}</span>
                            </div>
                            <div class="telemetry-kv">
                                <span class="telemetry-k">Last Sync</span>
                                <span class="telemetry-v mono-num">${escapeHTML(p.sync_author || 'N/A')} (${escapeHTML(p.sync_ip || 'N/A')}) · ${escapeHTML(lastSync)}</span>
                            </div>
                        </div>
                    `
                    : '';

                const isWsBound = Boolean(p.workspace_bound);
                const strictFixedOn = Number(p.strict_fixed_doc_folders ?? 1) !== 0;
                const syncDiskOn = Number(p.sync_uploads_to_disk ?? 1) !== 0;
                const wsStatusBadgeHtml = isWsBound
                    ? `<span class="ws-binding-badge is-bound"><i class="fa-solid fa-circle-check" aria-hidden="true"></i> ${isAdmin ? 'Đã gắn Workspace' : 'Đã gắn thư mục dự án'}</span>`
                    : '<span class="ws-binding-badge is-unbound"><i class="fa-solid fa-triangle-exclamation" aria-hidden="true"></i> Chưa gắn Workspace (Fail-Closed)</span>';
                const parentProgBadgeHtml = (isAdmin && p.parent_program)
                    ? `<span class="ws-binding-badge is-info"><i class="fa-solid fa-layer-group" aria-hidden="true"></i> ${escapeHTML(p.parent_program)}</span>`
                    : '';
                const strictBadgeHtml = `<span class="ws-binding-badge">${strictFixedOn ? 'Taxonomy 01..11: Bật' : 'Taxonomy 01..11: Tắt'}</span>`;
                const syncDiskBadgeHtml = `<span class="ws-binding-badge">${syncDiskOn ? 'Đồng bộ đĩa: Bật' : 'Đồng bộ đĩa: Tắt'}</span>`;
                const adminWsPathsHtml = (isAdmin && isWsBound)
                    ? `<div class="ws-binding-paths code-font">
                            <span>root: <strong>${escapeHTML(p.workspace_root_id || 'primary')}</strong></span>
                            <span>ws: <strong>${escapeHTML(p.workspace_rel_path || '')}</strong></span>
                            ${p.source_rel_path ? `<span>source: <strong>${escapeHTML(p.source_rel_path)}</strong></span>` : ''}
                            ${p.docs_rel_path ? `<span>docs: <strong>${escapeHTML(p.docs_rel_path)}</strong></span>` : ''}
                       </div>`
                    : '';
                const wsBindingStripHtml = `
                    <div class="ws-binding-strip">
                        ${wsStatusBadgeHtml}
                        ${parentProgBadgeHtml}
                        ${strictBadgeHtml}
                        ${syncDiskBadgeHtml}
                        ${adminWsPathsHtml}
                    </div>
                `;
                const bindWsBtnHtml = isAdmin
                    ? `<button type="button" class="btn btn-secondary btn-sm btn-bind-workspace">
                            <i class="fa-solid fa-folder-open" aria-hidden="true"></i> Gắn Workspace
                       </button>`
                    : '';
                const scaffoldWsBtnHtml = isAdmin
                    ? `<button type="button" class="btn btn-secondary btn-sm btn-scaffold-workspace">
                            <i class="fa-solid fa-folder-plus" aria-hidden="true"></i> Khởi tạo source/ + document/01..11
                       </button>`
                    : '';

                const sourcesCount = Array.isArray(p.sources) ? p.sources.length : 0;
                const sharedDocCount = Number(p.shared_doc_count ?? 0) || 0;
                const relationCount = Number(p.relation_count ?? 0) || 0;
                const manageSourcesLinkHtml = `<a href="/app/workspace/sources?project=${encodeURIComponent(p.project_id)}" class="btn btn-secondary btn-sm" data-route-link><i class="fa-solid fa-sitemap" aria-hidden="true"></i> Manage Sources &amp; Relations</a>`;

                card.innerHTML = `
                    <div class="project-topo-header">
                        <div class="project-topo-title-group">
                            <span class="account-username">${escapeHTML(p.name || p.project_id)}</span>
                            <span class="account-role-badge collaborator">${escapeHTML(p.project_id)}</span>
                            <span class="backend-pill ${escapeHTML(backendPillClass)}">${escapeHTML(backendPillLabel)}</span>
                            <span class="db-badge">DB: ${escapeHTML(p.db_name)}</span>
                        </div>
                        <div class="project-hub-badges mono-num">
                            <span class="project-hub-badge"><i class="fa-solid fa-cubes-stacked" aria-hidden="true"></i> Sources: <strong>${escapeHTML(sourcesCount)}</strong></span>
                            <span class="project-hub-badge"><i class="fa-solid fa-book-open" aria-hidden="true"></i> Shared Docs: <strong>${escapeHTML(sharedDocCount)}</strong></span>
                            <span class="project-hub-badge"><i class="fa-solid fa-diagram-project" aria-hidden="true"></i> Relations: <strong>${escapeHTML(relationCount)}</strong></span>
                        </div>
                    </div>
                    <div class="info-text">${escapeHTML(p.description || 'No description provided.')}</div>
                    ${wsBindingStripHtml}
                    ${metaGridHtml}
                    <div class="branch-schema-section">
                        <span class="branch-schema-heading">Branch Schemas (${escapeHTML(branches.length)})</span>
                        <div class="branch-schema-table-wrap">
                            <table class="branch-schema-table">
                                <thead>
                                    <tr>
                                        <th>Branch</th>
                                        <th>Physical Schema</th>
                                        <th>Capabilities</th>
                                        <th>Live Counts</th>
                                        <th>Actions</th>
                                    </tr>
                                </thead>
                                <tbody>${branchRowsHtml}</tbody>
                            </table>
                        </div>
                    </div>
                    <div class="telemetry-kv">
                        <span class="telemetry-k">Graphify Sync CLI</span>
                        <div class="project-cli-snippet">
                            <code class="code-font project-cli-code">${escapeHTML(graphifySyncCmd)}</code>
                            <button type="button" class="btn btn-secondary btn-sm btn-copy-cmd" data-cmd="${escapeHTML(graphifySyncCmd)}" title="Copy graphify-sync command">
                                <i class="fa-solid fa-copy" aria-hidden="true"></i> Copy
                            </button>
                        </div>
                    </div>
                    <div class="project-card-actions">${bindWsBtnHtml}${scaffoldWsBtnHtml}${manageSourcesLinkHtml}${newBranchBtnHtml}${dropProjectBtnHtml}</div>
                `;

                const bindWsBtn = card.querySelector('.btn-bind-workspace');
                if (bindWsBtn) {
                    bindWsBtn.addEventListener('click', () => openWsBindDialog(p));
                }

                const scaffoldWsBtn = card.querySelector('.btn-scaffold-workspace');
                if (scaffoldWsBtn) {
                    scaffoldWsBtn.addEventListener('click', () => {
                        if (!p.workspace_bound) {
                            openWsBindDialog(p);
                            return;
                        }
                        runProjectWorkspaceScaffold(p.project_id, { triggerBtn: scaffoldWsBtn });
                    });
                }

                card.querySelectorAll('.btn-switch-branch-schema').forEach(btn => {
                    btn.addEventListener('click', () => {
                        const projId = btn.getAttribute('data-project') || p.project_id;
                        const brName = btn.getAttribute('data-branch') || rootBranch;
                        switchWorkspaceContext(projId, brName);
                    });
                });

                card.querySelectorAll('.btn-drop-branch-schema').forEach(btn => {
                    btn.addEventListener('click', () => {
                        const projId = btn.getAttribute('data-project') || p.project_id;
                        const brName = btn.getAttribute('data-branch') || '';
                        const scName = btn.getAttribute('data-schema') || '';
                        if (brName) dropBranchSchema(projId, brName, scName);
                    });
                });

                const newBranchBtn = card.querySelector('.btn-new-branch-schema');
                if (newBranchBtn) {
                    newBranchBtn.addEventListener('click', () => openNewBranchSchemaDialog(p));
                }

                const dropProjectBtn = card.querySelector('.btn-drop-project-db');
                if (dropProjectBtn) {
                    dropProjectBtn.addEventListener('click', () => deleteRegProject(p.project_id, p.db_name));
                }

                card.querySelectorAll('.btn-copy-cmd').forEach(copyBtn => {
                    copyBtn.addEventListener('click', async () => {
                        const cmd = copyBtn.getAttribute('data-cmd') || '';
                        const ok = await copyTextToClipboard(cmd, copyBtn.closest('dialog'));
                        if (ok) {
                            showToast('Sync command copied to clipboard.', 'success', 2500);
                        } else {
                            showToast('Copy failed: clipboard unavailable or blocked.', 'error');
                        }
                    });
                });

                listContainer.appendChild(card);
            });
        } catch (err) {
            listContainer.innerHTML = `<div class="error-msg is-visible">Error: ${escapeHTML(err.message)}</div>`;
        }
    }

    // =========================================================================
    // 16b. Admin Workspace Binding & 1-Click Scaffolding Dialog
    // =========================================================================
    const wsBindState = {
        projectId: '',
        rootId: 'primary',
        currentRelPath: '',
        parentRelPath: null
    };
    let wsBindEventsBound = false;

    function normalizeWsChildRelPath(wsRel, rawChild) {
        const cleanWs = String(wsRel || '').trim().replace(/\\/g, '/').replace(/^\/+|\/+$/g, '');
        const cleanChild = String(rawChild || '').trim().replace(/\\/g, '/').replace(/^\/+|\/+$/g, '');
        if (!cleanChild) return undefined;
        if (!cleanWs || cleanChild === cleanWs || cleanChild.startsWith(`${cleanWs}/`)) {
            return cleanChild;
        }
        return `${cleanWs}/${cleanChild}`;
    }

    function setWsBindError(msg) {
        const errEl = document.getElementById('wsBindError');
        if (!errEl) return;
        const text = String(msg || '').trim();
        errEl.textContent = text;
        errEl.classList.toggle('is-visible', Boolean(text));
    }

    async function loadWsBindRoots(projectId, preferredRootId = 'primary') {
        const sel = document.getElementById('wsBindRootSelect');
        if (!sel) return;
        sel.innerHTML = '<option value="primary">Đang tải workspace roots...</option>';
        try {
            const qs = new URLSearchParams({ project_id: projectId });
            const res = await fetch(`/graphify/workspace-roots?${qs.toString()}`);
            if (!res.ok) {
                const msg = res.status === 503
                    ? 'PB_PROJECT_WORKSPACE_ROOT chưa được cấu hình trên máy chủ (503).'
                    : await extractErrorMessage(res, 'Không thể tải danh sách workspace root.');
                sel.innerHTML = '<option value="primary">primary</option>';
                setWsBindError(msg);
                return;
            }
            const data = await res.json();
            const roots = Array.isArray(data?.roots) ? data.roots : [];
            sel.innerHTML = '';
            if (roots.length === 0) {
                sel.innerHTML = '<option value="primary">primary</option>';
                setWsBindError('Không tìm thấy workspace root khả dụng.');
                return;
            }
            roots.forEach(r => {
                const opt = document.createElement('option');
                opt.value = String(r.root_id || 'primary');
                opt.textContent = `${r.label || r.root_id} (${r.root_id})`;
                sel.appendChild(opt);
            });
            const target = roots.some(r => String(r.root_id) === String(preferredRootId))
                ? preferredRootId
                : String(roots[0].root_id || 'primary');
            sel.value = target;
            wsBindState.rootId = target;
            await browseWsBindDirectory(target, '');
        } catch (err) {
            setWsBindError(err?.message || 'Không thể tải danh sách workspace root.');
        }
    }

    async function browseWsBindDirectory(rootId, relPath = '') {
        const listEl = document.getElementById('wsBindBrowserList');
        const crumbsEl = document.getElementById('wsBindBrowserCrumbs');
        if (!listEl) return;
        listEl.innerHTML = '<div class="placeholder-item"><i class="fa-solid fa-folder-open" aria-hidden="true"></i> Đang tải thư mục...</div>';
        setWsBindError('');
        try {
            const qs = new URLSearchParams({
                root_id: rootId || 'primary',
                rel_path: relPath || '',
                project_id: wsBindState.projectId || 'default'
            });
            const res = await fetch(`/graphify/workspace-browse?${qs.toString()}`);
            if (!res.ok) {
                const msg = res.status === 503
                    ? 'PB_PROJECT_WORKSPACE_ROOT chưa được cấu hình trên máy chủ (503).'
                    : await extractErrorMessage(res, 'Không thể duyệt thư mục trên máy chủ.');
                listEl.innerHTML = '<div class="placeholder-item">Không thể tải thư mục.</div>';
                setWsBindError(msg);
                return;
            }
            const data = await res.json();
            wsBindState.rootId = String(data?.root_id || rootId || 'primary');
            wsBindState.currentRelPath = String(data?.rel_path || '');
            wsBindState.parentRelPath = data?.parent_rel_path ?? null;

            if (crumbsEl) {
                crumbsEl.textContent = '';
                const crumbs = Array.isArray(data?.breadcrumbs) && data.breadcrumbs.length > 0
                    ? data.breadcrumbs
                    : [{ label: data?.root_label || wsBindState.rootId, rel_path: '' }];
                crumbs.forEach((c, idx) => {
                    if (idx > 0) {
                        const sep = document.createElement('span');
                        sep.textContent = '/';
                        crumbsEl.appendChild(sep);
                    }
                    const btn = document.createElement('button');
                    btn.type = 'button';
                    btn.className = 'btn btn-secondary btn-sm';
                    btn.textContent = String(c?.label || 'root');
                    btn.addEventListener('click', () => {
                        browseWsBindDirectory(wsBindState.rootId, String(c?.rel_path || ''));
                    });
                    crumbsEl.appendChild(btn);
                });
            }

            listEl.textContent = '';
            if (wsBindState.parentRelPath !== null && wsBindState.parentRelPath !== undefined) {
                const upBtn = document.createElement('button');
                upBtn.type = 'button';
                upBtn.className = 'ws-browser-item';
                upBtn.innerHTML = '<span><i class="fa-solid fa-folder-open" aria-hidden="true"></i> .. (Thư mục cha)</span>';
                upBtn.addEventListener('click', () => {
                    browseWsBindDirectory(wsBindState.rootId, String(wsBindState.parentRelPath || ''));
                });
                listEl.appendChild(upBtn);
            }
            const entries = Array.isArray(data?.entries) ? data.entries : [];
            if (entries.length === 0) {
                const empty = document.createElement('div');
                empty.className = 'placeholder-item';
                empty.textContent = 'Không có thư mục con nào tại đây.';
                listEl.appendChild(empty);
                return;
            }
            entries.forEach(ent => {
                const rowBtn = document.createElement('button');
                rowBtn.type = 'button';
                rowBtn.className = 'ws-browser-item';
                const gitTag = ent.is_git_repo ? ' <span class="ws-binding-badge is-info">git</span>' : '';
                rowBtn.innerHTML = `<span><i class="fa-solid fa-folder-open" aria-hidden="true"></i> ${escapeHTML(ent.name)}</span>${gitTag}`;
                rowBtn.addEventListener('click', () => {
                    browseWsBindDirectory(wsBindState.rootId, String(ent.rel_path || ''));
                });
                listEl.appendChild(rowBtn);
            });
        } catch (err) {
            listEl.innerHTML = '<div class="placeholder-item">Lỗi duyệt thư mục.</div>';
            setWsBindError(err?.message || 'Không thể duyệt thư mục.');
        }
    }

    async function openWsBindDialog(projectTopo) {
        const dlg = document.getElementById('wsBindDialog');
        if (!dlg || !projectTopo) return;
        const pid = toDisplayText(projectTopo.project_id || projectTopo.id, '').trim();
        if (!pid) return;
        wsBindState.projectId = pid;
        wsBindState.rootId = toDisplayText(projectTopo.workspace_root_id, 'primary') || 'primary';
        wsBindState.currentRelPath = '';

        const pidInput = document.getElementById('wsBindProjectId');
        const pidLabel = document.getElementById('wsBindProjectLabel');
        const parentInput = document.getElementById('wsBindParentProgram');
        const wsInput = document.getElementById('wsBindWorkspaceRelPath');
        const srcInput = document.getElementById('wsBindSourceRelPath');
        const docsInput = document.getElementById('wsBindDocsRelPath');
        const strictChk = document.getElementById('wsBindStrictFixed');
        const syncChk = document.getElementById('wsBindSyncDisk');
        const unbindBtn = document.getElementById('btnWsUnbind');

        if (pidInput) pidInput.value = pid;
        if (pidLabel) pidLabel.textContent = pid;
        if (parentInput) parentInput.value = projectTopo.parent_program || '';
        if (wsInput) wsInput.value = projectTopo.workspace_rel_path || '';
        if (srcInput) srcInput.value = projectTopo.source_rel_path || '';
        if (docsInput) docsInput.value = projectTopo.docs_rel_path || '';
        if (strictChk) strictChk.checked = Number(projectTopo.strict_fixed_doc_folders ?? 1) !== 0;
        if (syncChk) syncChk.checked = Number(projectTopo.sync_uploads_to_disk ?? 1) !== 0;
        if (unbindBtn) unbindBtn.hidden = !projectTopo.workspace_bound;

        setWsBindError('');
        if (!dlg.open) dlg.showModal();
        await loadWsBindRoots(pid, wsBindState.rootId);
    }

    async function saveWsBindingFromDialog({ scaffoldAfter = false } = {}) {
        const pid = (document.getElementById('wsBindProjectId')?.value || '').trim();
        if (!pid) return;
        const rootId = (document.getElementById('wsBindRootSelect')?.value || 'primary').trim() || 'primary';
        const parentProg = (document.getElementById('wsBindParentProgram')?.value || '').trim();
        const wsRel = (document.getElementById('wsBindWorkspaceRelPath')?.value || '').trim();
        const rawSrc = (document.getElementById('wsBindSourceRelPath')?.value || '').trim();
        const rawDocs = (document.getElementById('wsBindDocsRelPath')?.value || '').trim();
        const strictFixed = Boolean(document.getElementById('wsBindStrictFixed')?.checked);
        const syncDisk = Boolean(document.getElementById('wsBindSyncDisk')?.checked);

        if (!wsRel || wsRel === '.' || wsRel === '..') {
            setWsBindError('Vui lòng chọn hoặc nhập workspace_rel_path hợp lệ (không rỗng).');
            return;
        }

        const payload = {
            parent_program: parentProg || null,
            workspace_root_id: rootId,
            workspace_rel_path: wsRel,
            strict_fixed_doc_folders: strictFixed,
            sync_uploads_to_disk: syncDisk
        };
        const normSrc = normalizeWsChildRelPath(wsRel, rawSrc || 'source');
        const normDocs = normalizeWsChildRelPath(wsRel, rawDocs || 'document');
        if (normSrc) payload.source_rel_path = normSrc;
        if (normDocs) payload.docs_rel_path = normDocs;

        const saveBtn = document.getElementById('btnWsBindSave');
        const scafBtn = document.getElementById('btnWsScaffoldInDialog');
        if (saveBtn) saveBtn.disabled = true;
        if (scafBtn) scafBtn.disabled = true;
        setWsBindError('');
        try {
            const res = await fetch(`/master/projects/${encodeURIComponent(pid)}`, {
                method: 'PATCH',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload)
            });
            if (!res.ok) {
                throw new Error(await extractErrorMessage(res, 'Lưu gắn kết Workspace thất bại.'));
            }
            if (scaffoldAfter) {
                await runProjectWorkspaceScaffold(pid, {
                    overrideBody: {
                        workspace_root_id: rootId,
                        workspace_rel_path: wsRel,
                        source_rel_path: normSrc,
                        docs_rel_path: normDocs,
                        save_doc_target: true
                    }
                });
            } else {
                showToast(`Đã gắn Workspace cho dự án '${pid}'.`, 'success', 3500);
            }
            const dlg = document.getElementById('wsBindDialog');
            if (dlg && dlg.open) dlg.close();
            await loadProjectsList();
        } catch (err) {
            setWsBindError(err?.message || 'Lỗi lưu gắn kết Workspace.');
        } finally {
            if (saveBtn) saveBtn.disabled = false;
            if (scafBtn) scafBtn.disabled = false;
        }
    }

    async function runProjectWorkspaceScaffold(projectId, { triggerBtn = null, overrideBody = null } = {}) {
        const pid = String(projectId || '').trim();
        if (!pid) return;
        if (triggerBtn) triggerBtn.disabled = true;
        try {
            const res = await fetch(`/master/projects/${encodeURIComponent(pid)}/scaffold-workspace`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(overrideBody || { save_doc_target: true })
            });
            if (!res.ok) {
                throw new Error(await extractErrorMessage(res, 'Khởi tạo thư mục Workspace thất bại.'));
            }
            const data = await res.json();
            const createdPhys = Array.isArray(data?.created_physical) ? data.created_physical.length : 0;
            const createdVirt = Array.isArray(data?.created_virtual) ? data.created_virtual.length : 0;
            const targetSaved = data?.doc_build_target ? ' · Đã lưu Doc Build Target mặc định' : '';
            showToast(
                `Đã khởi tạo source/ + document/01..11 cho '${pid}' (tạo mới: ${createdPhys} thư mục đĩa, ${createdVirt} thư mục ảo${targetSaved}).`,
                'success',
                5000
            );
            await loadProjectsList();
        } catch (err) {
            showToast('Lỗi khởi tạo Workspace: ' + (err?.message || 'Không xác định'), 'error');
            setWsBindError(err?.message || 'Lỗi khởi tạo Workspace.');
        } finally {
            if (triggerBtn) triggerBtn.disabled = false;
        }
    }

    function bindWsBindDialogEvents() {
        if (wsBindEventsBound) return;
        const dlg = document.getElementById('wsBindDialog');
        const form = document.getElementById('wsBindForm');
        if (!dlg || !form) return;
        wsBindEventsBound = true;

        const closeDlg = () => {
            if (dlg.open) dlg.close();
        };
        document.getElementById('btnCloseWsBindDialog')?.addEventListener('click', closeDlg);
        document.getElementById('btnCancelWsBind')?.addEventListener('click', closeDlg);
        document.getElementById('wsBindRootSelect')?.addEventListener('change', (e) => {
            const nextRoot = String(e.target?.value || 'primary');
            wsBindState.rootId = nextRoot;
            browseWsBindDirectory(nextRoot, '');
        });
        document.getElementById('btnWsUseCurrentDir')?.addEventListener('click', () => {
            const rel = String(wsBindState.currentRelPath || '').trim();
            if (!rel) {
                setWsBindError('Hãy đi vào một thư mục con của dự án trước khi chọn.');
                return;
            }
            const wsInput = document.getElementById('wsBindWorkspaceRelPath');
            const srcInput = document.getElementById('wsBindSourceRelPath');
            const docsInput = document.getElementById('wsBindDocsRelPath');
            const parentInput = document.getElementById('wsBindParentProgram');
            if (wsInput) wsInput.value = rel;
            if (srcInput) srcInput.value = `${rel}/source`;
            if (docsInput) docsInput.value = `${rel}/document`;
            if (parentInput && rel.includes('/')) {
                parentInput.value = rel.split('/')[0];
            }
            setWsBindError('');
        });
        document.getElementById('btnWsScaffoldInDialog')?.addEventListener('click', () => {
            saveWsBindingFromDialog({ scaffoldAfter: true });
        });
        document.getElementById('btnWsUnbind')?.addEventListener('click', async () => {
            const pid = (document.getElementById('wsBindProjectId')?.value || '').trim();
            if (!pid) return;
            const ok = await confirmAction({
                title: 'Gỡ gắn kết Workspace',
                message: `Gỡ gắn kết thư mục Workspace của '${pid}'? Người dùng không phải Admin sẽ bị chặn fail-closed (403) cho tới khi gắn lại.`,
                confirmLabel: 'Gỡ gắn kết',
                danger: true
            });
            if (!ok) return;
            try {
                const res = await fetch(`/master/projects/${encodeURIComponent(pid)}`, {
                    method: 'PATCH',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ workspace_rel_path: null })
                });
                if (!res.ok) throw new Error(await extractErrorMessage(res, 'Gỡ gắn kết thất bại.'));
                showToast(`Đã gỡ gắn kết Workspace của '${pid}'.`, 'success', 3500);
                closeDlg();
                await loadProjectsList();
            } catch (err) {
                setWsBindError(err?.message || 'Lỗi gỡ gắn kết.');
            }
        });
        form.addEventListener('submit', (e) => {
            e.preventDefault();
            saveWsBindingFromDialog({ scaffoldAfter: false });
        });
    }

    async function saveProject(e) {
        e.preventDefault();
        const id = (document.getElementById('regProjectId')?.value || '').trim();
        const name = (document.getElementById('regProjectName')?.value || '').trim();
        const description = (document.getElementById('regProjectDesc')?.value || '').trim();
        if (!id || !name) {
            showToast('Project ID and Display Name are required.', 'warning');
            return;
        }

        try {
            const res = await fetch('/codegraph/projects', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ id, name, description })
            });
            if (!res.ok) throw new Error(await extractErrorMessage(res, 'Failed to register project'));

            showToast(`Project database for '${name}' provisioned successfully.`, 'success');
            document.getElementById('projectRegistryForm')?.reset();
            updateRegDbPreview();
            await loadProjects();
            await loadProjectsList();
        } catch (err) {
            showToast('Error provisioning project database: ' + err.message, 'error');
        }
    }

    async function deleteRegProject(projectId, dbName = '') {
        const dbLabel = dbName || sanitizeProjectDbName(projectId);
        const ok = await confirmAction({
            title: 'Drop Project Database',
            message: `Are you sure you want to drop project '${projectId}' (database '${dbLabel}')? This permanently removes all branch schemas, graph nodes, documents, and memories.`,
            confirmLabel: 'Drop Project DB',
            danger: true
        });
        if (!ok) return;

        try {
            const res = await fetch(`/codegraph/projects/${encodeURIComponent(projectId)}`, { method: 'DELETE' });
            if (!res.ok) throw new Error(await extractErrorMessage(res, 'Failed to drop project database'));
            showToast(`Project database '${projectId}' dropped.`, 'success');
            if (localStorage.getItem('activeProject') === projectId) {
                const allowedAfterDrop = getAllowedProjectsForAccount(currentAccount);
                localStorage.setItem('activeProject', (allowedAfterDrop && allowedAfterDrop.length > 0) ? allowedAfterDrop[0] : 'default');
            }
            await loadProjects();
            await loadProjectsList();
        } catch (err) {
            showToast('Error dropping project database: ' + err.message, 'error');
        }
    }

    // =========================================================================
    // 16b. Multi-Source Hub, Shared Docs (__shared__) & Cross-Source Relations
    // =========================================================================
    function syncSourcesHubSelects(sources) {
        const list = Array.isArray(sources) ? sources : [];
        const sourceIds = list.map(s => toDisplayText(s?.source_id, '').trim()).filter(Boolean);

        if (bindSharedTargetSource) {
            const prev = bindSharedTargetSource.value || '*';
            bindSharedTargetSource.innerHTML = '<option value="*">All Sub-Sources (*)</option>';
            sourceIds.forEach(sid => {
                const opt = document.createElement('option');
                opt.value = sid;
                opt.textContent = sid;
                bindSharedTargetSource.appendChild(opt);
            });
            if (Array.from(bindSharedTargetSource.options).some(o => o.value === prev)) {
                bindSharedTargetSource.value = prev;
            }
        }

        [relSrcSource, relDstSource].forEach((sel, idx) => {
            if (!sel) return;
            const prev = sel.value;
            sel.innerHTML = '';
            const defaults = idx === 0 ? ['__default__', '__shared__'] : ['__shared__', '__default__'];
            sourceIds.forEach(sid => {
                const opt = document.createElement('option');
                opt.value = sid;
                opt.textContent = sid;
                sel.appendChild(opt);
            });
            defaults.forEach(defId => {
                if (!sourceIds.includes(defId)) {
                    const opt = document.createElement('option');
                    opt.value = defId;
                    opt.textContent = defId === '__shared__' ? 'Shared Docs Hub (__shared__)' : '__default__';
                    sel.appendChild(opt);
                }
            });
            if (prev && Array.from(sel.options).some(o => o.value === prev)) {
                sel.value = prev;
            } else if (idx === 0 && sourceIds.length > 0) {
                sel.value = sourceIds[0];
            } else if (idx === 1 && sourceIds.length > 1) {
                sel.value = sourceIds[1];
            }
        });
    }

    function renderSourcesHubList(sources, baseProject) {
        if (!sourcesHubList) return;
        const list = Array.isArray(sources) ? sources : [];
        const isReader = isReaderRole();

        sourcesHubList.innerHTML = '';
        if (list.length === 0) {
            sourcesHubList.innerHTML = '<div class="placeholder-item">No child sub-sources registered yet. Use the form above to register your first sub-source (e.g. backend-api, web-ui).</div>';
            return;
        }

        list.forEach(src => {
            const sid = toDisplayText(src?.source_id, '').trim();
            if (!sid) return;
            const dName = toDisplayText(src?.display_name, sid);
            const srcType = toDisplayText(src?.source_type, 'service');
            const version = toDisplayText(src?.current_version, '1.0.0');
            const syncGen = Number(src?.sync_generation ?? 0) || 0;
            const rootSchema = toDisplayText(src?.root_schema, 'pb_root');
            const rootBranch = toDisplayText(src?.root_branch, 'main');
            const status = toDisplayText(src?.status, 'active');

            const card = document.createElement('article');
            card.className = 'source-card-item';
            const focusBtnHtml = `<button type="button" class="btn btn-secondary btn-sm btn-focus-source" data-source="${escapeHTML(sid)}"><i class="fa-solid fa-crosshairs" aria-hidden="true"></i> Focus</button>`;
            const upgradeBtnHtml = !isReader
                ? `<button type="button" class="btn btn-secondary btn-sm btn-upgrade-source" data-source="${escapeHTML(sid)}" data-version="${escapeHTML(version)}" data-branch="${escapeHTML(rootBranch)}"><i class="fa-solid fa-arrow-up-right-dots" aria-hidden="true"></i> Upgrade</button>`
                : '';
            const dropBtnHtml = !isReader
                ? `<button type="button" class="btn btn-danger btn-sm btn-drop-source" data-source="${escapeHTML(sid)}"><i class="fa-solid fa-trash-can" aria-hidden="true"></i> Drop</button>`
                : '';

            card.innerHTML = `
                <div class="source-card-header">
                    <div class="source-card-title">
                        <span class="account-username">${escapeHTML(dName)}</span>
                        <span class="account-role-badge collaborator code-font">${escapeHTML(sid)}</span>
                        <span class="status-tag info">${escapeHTML(srcType)}</span>
                    </div>
                    <span class="status-tag ${status === 'active' ? 'success' : 'warning'}">${escapeHTML(status)}</span>
                </div>
                <div class="source-card-meta">
                    <span>Version: <strong>${escapeHTML(version)}</strong></span>
                    <span>Sync Gen: <strong>#${escapeHTML(syncGen)}</strong></span>
                    <span>Branch: <strong>${escapeHTML(rootBranch)}</strong></span>
                    <span>Root Schema: <code>${escapeHTML(rootSchema)}</code></span>
                </div>
                <div class="source-card-actions">
                    ${focusBtnHtml}
                    ${upgradeBtnHtml}
                    ${dropBtnHtml}
                </div>
            `;

            const focusBtn = card.querySelector('.btn-focus-source');
            if (focusBtn) {
                focusBtn.addEventListener('click', () => {
                    switchWorkspaceContext(baseProject, rootBranch, sid);
                });
            }
            const upgBtn = card.querySelector('.btn-upgrade-source');
            if (upgBtn) {
                upgBtn.addEventListener('click', () => openUpgradeSourceDialog(src));
            }
            const dropBtn = card.querySelector('.btn-drop-source');
            if (dropBtn) {
                dropBtn.addEventListener('click', () => dropProjectSource(baseProject, sid));
            }

            sourcesHubList.appendChild(card);
        });
    }

    function renderSharedDocBindingsList(bindings) {
        if (!sharedDocBindingsList) return;
        const list = Array.isArray(bindings) ? bindings : [];
        sharedDocBindingsList.innerHTML = '';
        if (list.length === 0) {
            sharedDocBindingsList.innerHTML = '<div class="placeholder-item">No shared document bindings configured for this project yet.</div>';
            return;
        }

        list.forEach(b => {
            const docKey = toDisplayText(b?.doc_key, 'unknown');
            const targetSrc = toDisplayText(b?.target_source_id, '*');
            const role = toDisplayText(b?.binding_role, 'reference');
            const pinnedVer = toDisplayText(b?.pinned_version, '').trim();
            const priority = b?.priority !== undefined && b?.priority !== null ? b.priority : 1.0;
            const status = toDisplayText(b?.status, 'active');

            const card = document.createElement('article');
            card.className = 'source-card-item';
            card.innerHTML = `
                <div class="source-card-header">
                    <div class="source-card-title">
                        <span class="account-username code-font">${escapeHTML(docKey)}</span>
                        <span class="status-tag info">${escapeHTML(role)}</span>
                    </div>
                    <span class="status-tag ${status === 'active' ? 'success' : 'warning'}">${escapeHTML(status)}</span>
                </div>
                <div class="source-card-meta">
                    <span>Target: <strong>${escapeHTML(targetSrc === '*' ? 'All Sources (*)' : targetSrc)}</strong></span>
                    ${pinnedVer ? `<span>Pinned: <strong>${escapeHTML(pinnedVer)}</strong></span>` : ''}
                    <span>Priority: <strong>${escapeHTML(priority)}</strong></span>
                </div>
            `;
            sharedDocBindingsList.appendChild(card);
        });
    }

    function renderFilteredCrossSourceRelations() {
        if (!crossSourceRelationsList) return;
        const statusFilter = (relFilterStatus?.value || '').trim().toLowerCase();
        const typeFilter = (relFilterType?.value || '').trim().toLowerCase();
        const textFilter = (relFilterText?.value || '').trim().toLowerCase();
        const isReader = isReaderRole();
        const { baseProject } = getProjectContext();

        const filtered = (sourcesHubRelationsCache || []).filter(rel => {
            const st = String(rel?.status || 'active').toLowerCase();
            const rt = String(rel?.relation_type || '').toLowerCase();
            if (statusFilter && st !== statusFilter) return false;
            if (typeFilter && rt !== typeFilter) return false;
            if (textFilter) {
                const haystack = [
                    rel?.id,
                    rel?.src_source_id,
                    rel?.dst_source_id,
                    rel?.relation_type,
                    rel?.contract_key,
                    rel?.origin
                ].map(v => toDisplayText(v, '')).join(' ').toLowerCase();
                if (!haystack.includes(textFilter)) return false;
            }
            return true;
        });

        crossSourceRelationsList.innerHTML = '';
        if (filtered.length === 0) {
            crossSourceRelationsList.innerHTML = '<div class="placeholder-item">No cross-source relations match the current filter.</div>';
            return;
        }

        filtered.forEach(rel => {
            const relId = toDisplayText(rel?.id, '').trim();
            const srcSid = toDisplayText(rel?.src_source_id, '__default__');
            const dstSid = toDisplayText(rel?.dst_source_id, '__shared__');
            const relType = toDisplayText(rel?.relation_type, 'calls_api');
            const contractKey = toDisplayText(rel?.contract_key, '').trim();
            const origin = toDisplayText(rel?.origin, 'manual');
            const confidence = toDisplayText(rel?.confidence, 'MANUAL');
            const status = toDisplayText(rel?.status, 'active').toLowerCase();
            const allowedStatuses = new Set(['active', 'drifted', 'stale', 'pinned', 'rejected']);
            const statusClass = allowedStatuses.has(status) ? status : 'active';

            const row = document.createElement('article');
            row.className = `relation-row-card${status === 'drifted' ? ' is-drifted' : ''}${status === 'stale' ? ' is-stale' : ''}`;

            const actionsHtml = !isReader
                ? `
                    <div class="relation-row-actions">
                        <button type="button" class="btn btn-secondary btn-sm btn-pin-relation" ${status === 'pinned' ? 'disabled' : ''}>
                            <i class="fa-solid fa-thumbtack" aria-hidden="true"></i> Pin
                        </button>
                        <button type="button" class="btn btn-secondary btn-sm btn-reject-relation" ${status === 'rejected' ? 'disabled' : ''}>
                            <i class="fa-solid fa-ban" aria-hidden="true"></i> Reject
                        </button>
                        <button type="button" class="btn btn-danger btn-sm btn-delete-relation">
                            <i class="fa-solid fa-trash-can" aria-hidden="true"></i> Delete
                        </button>
                    </div>
                `
                : '';

            row.innerHTML = `
                <div class="relation-row-main">
                    <div class="relation-edge-path">
                        <code class="code-font">${escapeHTML(srcSid)}</code>
                        <span aria-hidden="true">&rarr;</span>
                        <span class="relation-type-pill">${escapeHTML(relType)}</span>
                        <span aria-hidden="true">&rarr;</span>
                        <code class="code-font">${escapeHTML(dstSid)}</code>
                        <span class="relation-status-badge status-${escapeHTML(statusClass)}">${escapeHTML(status)}</span>
                    </div>
                    <div class="relation-meta-line">
                        ${contractKey ? `<span>Contract: <code>${escapeHTML(contractKey)}</code></span>` : '<span>Contract: (untyped)</span>'}
                        <span>Origin: ${escapeHTML(origin)}</span>
                        <span>Confidence: ${escapeHTML(confidence)}</span>
                        ${relId ? `<span>ID: <code>${escapeHTML(relId)}</code></span>` : ''}
                    </div>
                </div>
                ${actionsHtml}
            `;

            const pinBtn = row.querySelector('.btn-pin-relation');
            if (pinBtn && relId) {
                pinBtn.addEventListener('click', () => updateCrossSourceRelation(baseProject, relId, { status: 'pinned', pin: true }));
            }
            const rejectBtn = row.querySelector('.btn-reject-relation');
            if (rejectBtn && relId) {
                rejectBtn.addEventListener('click', () => updateCrossSourceRelation(baseProject, relId, { status: 'rejected', pin: false }));
            }
            const delBtn = row.querySelector('.btn-delete-relation');
            if (delBtn && relId) {
                delBtn.addEventListener('click', () => deleteCrossSourceRelation(baseProject, relId, `${srcSid} → ${dstSid}`));
            }

            crossSourceRelationsList.appendChild(row);
        });
    }

    async function loadSourcesHub() {
        const { baseProject } = getProjectContext();
        if (sourcesHubProjectBadge) {
            sourcesHubProjectBadge.textContent = `Project: ${baseProject}`;
        }
        if (sourcesHubList) {
            sourcesHubList.innerHTML = '<div class="loader"><i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> Loading sub-sources...</div>';
        }
        if (sharedDocBindingsList) {
            sharedDocBindingsList.innerHTML = '<div class="loader"><i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> Loading shared bindings...</div>';
        }
        if (crossSourceRelationsList) {
            crossSourceRelationsList.innerHTML = '<div class="loader"><i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> Loading cross-source relations...</div>';
        }

        const qProj = encodeURIComponent(baseProject);
        const [srcRes, bindRes, relRes] = await Promise.allSettled([
            fetch(`/master/sources?project_id=${qProj}`),
            fetch(`/sources/shared-bindings?project_id=${qProj}`),
            fetch(`/master/relations?project_id=${qProj}`)
        ]);

        if (srcRes.status === 'fulfilled' && srcRes.value.ok) {
            try {
                const srcData = await srcRes.value.json();
                sourcesHubSourcesCache = Array.isArray(srcData.sources) ? srcData.sources : [];
                syncSourcesHubSelects(sourcesHubSourcesCache);
                renderSourcesHubList(sourcesHubSourcesCache, baseProject);
            } catch (err) {
                if (sourcesHubList) sourcesHubList.innerHTML = `<div class="error-msg is-visible">${escapeHTML(err.message)}</div>`;
            }
        } else if (sourcesHubList) {
            const msg = srcRes.status === 'fulfilled'
                ? await extractErrorMessage(srcRes.value, 'Failed to load sub-sources.')
                : 'Failed to load sub-sources.';
            sourcesHubList.innerHTML = `<div class="error-msg is-visible">${escapeHTML(msg)}</div>`;
        }

        if (bindRes.status === 'fulfilled' && bindRes.value.ok) {
            try {
                const bindData = await bindRes.value.json();
                renderSharedDocBindingsList(bindData.bindings || []);
            } catch (err) {
                if (sharedDocBindingsList) sharedDocBindingsList.innerHTML = `<div class="error-msg is-visible">${escapeHTML(err.message)}</div>`;
            }
        } else if (sharedDocBindingsList) {
            const msg = bindRes.status === 'fulfilled'
                ? await extractErrorMessage(bindRes.value, 'Failed to load shared bindings.')
                : 'Failed to load shared bindings.';
            sharedDocBindingsList.innerHTML = `<div class="error-msg is-visible">${escapeHTML(msg)}</div>`;
        }

        if (relRes.status === 'fulfilled' && relRes.value.ok) {
            try {
                const relData = await relRes.value.json();
                sourcesHubRelationsCache = Array.isArray(relData.relations) ? relData.relations : [];
                renderFilteredCrossSourceRelations();
            } catch (err) {
                if (crossSourceRelationsList) crossSourceRelationsList.innerHTML = `<div class="error-msg is-visible">${escapeHTML(err.message)}</div>`;
            }
        } else if (crossSourceRelationsList) {
            const msg = relRes.status === 'fulfilled'
                ? await extractErrorMessage(relRes.value, 'Failed to load cross-source relations.')
                : 'Failed to load cross-source relations.';
            crossSourceRelationsList.innerHTML = `<div class="error-msg is-visible">${escapeHTML(msg)}</div>`;
        }
    }

    async function registerProjectSource(e) {
        e.preventDefault();
        const { baseProject, branch } = getProjectContext();
        const sourceId = (regSourceId?.value || '').trim();
        const displayName = (regSourceDisplayName?.value || '').trim() || sourceId;
        const sourceType = regSourceType ? regSourceType.value : 'service';
        const currentVersion = (regSourceVersion?.value || '').trim() || '1.0.0';
        if (!sourceId) {
            showToast('Source ID is required.', 'warning');
            return;
        }
        if (btnRegisterSourceSubmit) btnRegisterSourceSubmit.disabled = true;
        try {
            const res = await fetch('/master/sources', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    project_id: baseProject,
                    source_id: sourceId,
                    display_name: displayName,
                    source_type: sourceType,
                    root_branch: branch || 'main',
                    current_version: currentVersion
                })
            });
            if (!res.ok) throw new Error(await extractErrorMessage(res, 'Failed to register sub-source.'));
            showToast(`Registered sub-source '${sourceId}' in '${baseProject}'.`, 'success');
            registerSourceForm?.reset();
            if (regSourceVersion) regSourceVersion.value = '1.0.0';
            await loadProjects();
            await loadSourcesHub();
        } catch (err) {
            showToast('Error registering sub-source: ' + err.message, 'error');
        } finally {
            if (btnRegisterSourceSubmit) btnRegisterSourceSubmit.disabled = false;
        }
    }

    function openUpgradeSourceDialog(src) {
        if (!upgradeSourceDialog) return;
        const sid = toDisplayText(src?.source_id, '').trim();
        const curVer = toDisplayText(src?.current_version, '1.0.0').trim();
        const curBranch = toDisplayText(src?.root_branch, 'main').trim() || 'main';
        if (upgradeSourceTargetId) upgradeSourceTargetId.value = sid;
        if (upgradeSourceDialogHint) {
            upgradeSourceDialogHint.textContent = `Source: ${sid} · Current Version: ${curVer}`;
        }
        if (upgradeSourceToVersion) upgradeSourceToVersion.value = curVer;
        if (upgradeSourceBranch) upgradeSourceBranch.value = curBranch;
        if (!upgradeSourceDialog.open) {
            upgradeSourceDialog.returnValue = '';
            upgradeSourceDialog.showModal();
        }
        if (upgradeSourceToVersion) {
            requestAnimationFrame(() => upgradeSourceToVersion.focus());
        }
    }

    async function submitUpgradeProjectSource(e) {
        e.preventDefault();
        const { baseProject } = getProjectContext();
        const sourceId = (upgradeSourceTargetId?.value || '').trim();
        const toVersion = (upgradeSourceToVersion?.value || '').trim();
        const upgradeMode = upgradeSourceMode ? upgradeSourceMode.value : 'delta';
        const branchName = (upgradeSourceBranch?.value || '').trim() || 'main';
        const actor = (currentAccount?.username || currentUser?.value || '').trim() || 'system';
        if (!sourceId || !toVersion) {
            showToast('Source ID and Target Version are required.', 'warning');
            return;
        }
        if (btnSubmitUpgradeSource) btnSubmitUpgradeSource.disabled = true;
        try {
            const res = await fetch(`/master/sources/${encodeURIComponent(sourceId)}/upgrade`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    project_id: baseProject,
                    branch_name: branchName,
                    to_version: toVersion,
                    upgrade_mode: upgradeMode,
                    actor
                })
            });
            if (!res.ok) throw new Error(await extractErrorMessage(res, 'Failed to upgrade sub-source.'));
            if (upgradeSourceDialog?.open) upgradeSourceDialog.close('upgraded');
            showToast(`Upgraded '${sourceId}' to ${toVersion} (${upgradeMode}).`, 'success');
            await loadProjects();
            await loadSourcesHub();
        } catch (err) {
            showToast('Error upgrading sub-source: ' + err.message, 'error');
        } finally {
            if (btnSubmitUpgradeSource) btnSubmitUpgradeSource.disabled = false;
        }
    }

    async function dropProjectSource(projectId, sourceId) {
        const ok = await confirmAction({
            title: 'Drop Sub-Source',
            message: `Are you sure you want to drop sub-source '${sourceId}' from project '${projectId}'? This removes its source registration and isolated schema metadata.`,
            confirmLabel: 'Drop Sub-Source',
            danger: true
        });
        if (!ok) return;
        try {
            const res = await fetch(
                `/master/sources/${encodeURIComponent(sourceId)}?project_id=${encodeURIComponent(projectId)}`,
                { method: 'DELETE' }
            );
            if (!res.ok) throw new Error(await extractErrorMessage(res, 'Failed to drop sub-source.'));
            showToast(`Sub-source '${sourceId}' dropped.`, 'success');
            if (localStorage.getItem(`source_${projectId}`) === sourceId) {
                localStorage.setItem(`source_${projectId}`, '');
            }
            await loadProjects();
            await loadSourcesHub();
        } catch (err) {
            showToast('Error dropping sub-source: ' + err.message, 'error');
        }
    }

    async function bindSharedDocument(e) {
        e.preventDefault();
        const { baseProject } = getProjectContext();
        const docKey = (bindSharedDocKey?.value || '').trim();
        const targetSourceId = (bindSharedTargetSource?.value || '*').trim() || '*';
        const bindingRole = bindSharedRole ? bindSharedRole.value : 'reference';
        if (!docKey) {
            showToast('Shared Document Key is required.', 'warning');
            return;
        }
        if (btnBindSharedDoc) btnBindSharedDoc.disabled = true;
        try {
            const res = await fetch('/sources/shared-bindings', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    project_id: baseProject,
                    doc_key: docKey,
                    target_source_id: targetSourceId,
                    binding_role: bindingRole
                })
            });
            if (!res.ok) throw new Error(await extractErrorMessage(res, 'Failed to bind shared document.'));
            showToast(`Bound shared doc '${docKey}' to '${targetSourceId}'.`, 'success');
            bindSharedDocForm?.reset();
            await loadProjects();
            await loadSourcesHub();
        } catch (err) {
            showToast('Error binding shared document: ' + err.message, 'error');
        } finally {
            if (btnBindSharedDoc) btnBindSharedDoc.disabled = false;
        }
    }

    async function createCrossSourceRelation(e) {
        e.preventDefault();
        const { baseProject, branch } = getProjectContext();
        const srcSourceId = (relSrcSource?.value || '').trim();
        const relationType = relTypeSelect ? relTypeSelect.value : 'calls_api';
        const dstSourceId = (relDstSource?.value || '').trim();
        const contractKey = (relContractKey?.value || '').trim();
        const createdBy = (currentAccount?.username || currentUser?.value || '').trim() || 'user';
        if (!srcSourceId || !dstSourceId) {
            showToast('Origin and Target sources are required.', 'warning');
            return;
        }
        if (btnCreateRelationSubmit) btnCreateRelationSubmit.disabled = true;
        try {
            const res = await fetch('/master/relations', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    project_id: baseProject,
                    src_source_id: srcSourceId,
                    dst_source_id: dstSourceId,
                    relation_type: relationType,
                    src_branch: branch || 'main',
                    dst_branch: branch || 'main',
                    contract_key: contractKey,
                    pin: true,
                    created_by: createdBy
                })
            });
            if (!res.ok) throw new Error(await extractErrorMessage(res, 'Failed to create relation.'));
            showToast(`Linked ${srcSourceId} → ${dstSourceId} (${relationType}).`, 'success');
            if (relContractKey) relContractKey.value = '';
            await loadProjects();
            await loadSourcesHub();
        } catch (err) {
            showToast('Error creating relation: ' + err.message, 'error');
        } finally {
            if (btnCreateRelationSubmit) btnCreateRelationSubmit.disabled = false;
        }
    }

    async function runAutoLinkSources() {
        const { baseProject, sourceId, branch } = getProjectContext();
        if (btnRunAutoLinkSources) {
            btnRunAutoLinkSources.disabled = true;
            btnRunAutoLinkSources.innerHTML = '<i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> Auto-Linking...';
        }
        try {
            const res = await fetch('/master/relations/auto-link', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    project_id: baseProject,
                    source_id: sourceId && sourceId !== '__shared__' ? sourceId : null,
                    branch: branch || 'main'
                })
            });
            if (!res.ok) throw new Error(await extractErrorMessage(res, 'Auto-linker failed.'));
            const data = await res.json();
            const created = data.created ?? data.relations_created ?? 0;
            const updated = data.updated ?? data.relations_updated ?? 0;
            const drifted = data.drifted ?? data.drifted_count ?? 0;
            showToast(`Auto-linker complete: ${created} created, ${updated} updated, ${drifted} drifted.`, 'success');
            await loadProjects();
            await loadSourcesHub();
        } catch (err) {
            showToast('Auto-linker error: ' + err.message, 'error');
        } finally {
            if (btnRunAutoLinkSources) {
                btnRunAutoLinkSources.disabled = false;
                btnRunAutoLinkSources.innerHTML = '<i class="fa-solid fa-wand-magic-sparkles" aria-hidden="true"></i> Run Auto-Linker';
            }
        }
    }

    async function updateCrossSourceRelation(projectId, relationId, payload) {
        try {
            const res = await fetch(
                `/master/relations/${encodeURIComponent(relationId)}?project_id=${encodeURIComponent(projectId)}`,
                {
                    method: 'PATCH',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ project_id: projectId, ...payload })
                }
            );
            if (!res.ok) throw new Error(await extractErrorMessage(res, 'Failed to update relation.'));
            showToast(`Relation updated (${payload.status || 'ok'}).`, 'success', 2600);
            await loadSourcesHub();
        } catch (err) {
            showToast('Error updating relation: ' + err.message, 'error');
        }
    }

    async function deleteCrossSourceRelation(projectId, relationId, label = '') {
        const ok = await confirmAction({
            title: 'Delete Cross-Source Relation',
            message: `Delete cross-source relation ${label ? `'${label}' ` : ''}(${relationId})?`,
            confirmLabel: 'Delete Relation',
            danger: true
        });
        if (!ok) return;
        try {
            const res = await fetch(
                `/master/relations/${encodeURIComponent(relationId)}?project_id=${encodeURIComponent(projectId)}`,
                { method: 'DELETE' }
            );
            if (!res.ok) throw new Error(await extractErrorMessage(res, 'Failed to delete relation.'));
            showToast('Cross-source relation deleted.', 'success', 2600);
            await loadProjects();
            await loadSourcesHub();
        } catch (err) {
            showToast('Error deleting relation: ' + err.message, 'error');
        }
    }

    // =========================================================================
    // 17. Unified KB & Traceability (/kb/*)
    // =========================================================================
    const KB_BUILD_TERMINAL_STATUSES = new Set(['completed', 'failed', 'cancelled']);
    const KB_LAYER_OPTIONS = [
        { value: 'source', label: 'Mã nguồn' },
        { value: 'docs', label: 'Tài liệu' },
        { value: 'tests', label: 'Kiểm thử' },
        { value: 'ignore', label: 'Bỏ qua' }
    ];

    let kbLayoutState = {
        project_id: '',
        entries: [],
        preserve_doc_folders: true,
        skip_heavy_ocr: true,
        excluded_dirs: [],
        max_doc_files: null,
        max_source_files: null
    };
    let kbLastAutoWorkspacePath = '';
    let kbLayoutRequestSeq = 0;

    const kbBuildJobsState = new Map();
    const kbBuildNotifiedTerminalJobs = new Set();
    let kbBuildJobsProjectId = '';
    let kbBuildPollTimer = null;
    let kbBuildPollInFlight = false;
    let kbBuildLifecycleBound = false;
    let kbBuildJobsRequestSeq = 0;

    function normalizeKbLayoutEntryForUi(raw) {
        const entry = raw && typeof raw === 'object' ? raw : {};
        const validLayers = new Set(['source', 'docs', 'tests', 'ignore']);
        const layerRaw = String(entry.layer || 'source').trim().toLowerCase();
        const layer = validLayers.has(layerRaw) ? layerRaw : 'source';
        const hasCounts = (
            typeof entry.file_count === 'number'
            || typeof entry.doc_count === 'number'
            || typeof entry.code_count === 'number'
        );
        return {
            path: String(entry.path ?? '').trim(),
            layer,
            doc_group: String(entry.doc_group ?? 'auto').trim() || 'auto',
            custom_label: String(entry.custom_label ?? '').trim(),
            preserve_folder: entry.preserve_folder !== false,
            enabled: entry.enabled !== false,
            file_count: hasCounts ? Number(entry.file_count ?? 0) : null,
            doc_count: hasCounts ? Number(entry.doc_count ?? 0) : null,
            code_count: hasCounts ? Number(entry.code_count ?? 0) : null
        };
    }

    function syncKbLayoutEntriesFromDom() {
        if (!kbLayoutTableBody) return kbLayoutState.entries;
        const rows = Array.from(kbLayoutTableBody.querySelectorAll('tr[data-kb-row-index]'));
        if (!rows.length) {
            return kbLayoutState.entries;
        }
        const nextEntries = rows.map((rowEl, fallbackIdx) => {
            const idx = parseInt(rowEl.getAttribute('data-kb-row-index') || String(fallbackIdx), 10);
            const prev = (Number.isInteger(idx) && kbLayoutState.entries[idx]) ? kbLayoutState.entries[idx] : {};
            const pathInput = rowEl.querySelector('[data-kb-field="path"]');
            const layerSelect = rowEl.querySelector('[data-kb-field="layer"]');
            const docGroupInput = rowEl.querySelector('[data-kb-field="doc_group"]');
            const enabledCheck = rowEl.querySelector('[data-kb-field="enabled"]');
            return {
                ...prev,
                path: pathInput ? pathInput.value.trim() : (prev.path || ''),
                layer: layerSelect ? layerSelect.value : (prev.layer || 'source'),
                doc_group: docGroupInput ? (docGroupInput.value.trim() || 'auto') : (prev.doc_group || 'auto'),
                enabled: enabledCheck ? Boolean(enabledCheck.checked) : (prev.enabled !== false)
            };
        });
        kbLayoutState.entries = nextEntries;
        return nextEntries;
    }

    function renderKbLayoutTable() {
        if (!kbLayoutTableBody) return;
        const entries = Array.isArray(kbLayoutState.entries) ? kbLayoutState.entries : [];
        const isReadOnly = userRole === 'reader';

        if (!entries.length) {
            kbLayoutTableBody.innerHTML = `
                <tr class="kb-layout-empty-row">
                    <td colspan="6" class="placeholder-item">Chưa có cấu trúc thư mục tùy chỉnh. Nhấn "Tự quét cấu trúc Server" hoặc "+ Thêm thư mục" để cấu hình.</td>
                </tr>
            `;
            return;
        }

        kbLayoutTableBody.innerHTML = entries.map((entry, idx) => {
            const norm = normalizeKbLayoutEntryForUi(entry);
            const layerOptionsHtml = KB_LAYER_OPTIONS.map((opt) => (
                `<option value="${escapeHTML(opt.value)}"${norm.layer === opt.value ? ' selected' : ''}>${escapeHTML(opt.label)}</option>`
            )).join('');

            const hasCounts = (
                norm.file_count !== null
                || norm.doc_count !== null
                || norm.code_count !== null
            );
            const countsHtml = hasCounts
                ? `
                    <div class="kb-discovery-badges">
                        <span class="kb-count-badge" title="Tổng số file">${escapeHTML(String(norm.file_count ?? 0))} files</span>
                        <span class="kb-count-badge is-doc" title="Số file tài liệu">${escapeHTML(String(norm.doc_count ?? 0))} docs</span>
                        <span class="kb-count-badge is-code" title="Số file mã nguồn">${escapeHTML(String(norm.code_count ?? 0))} code</span>
                    </div>
                `
                : '<span class="hint">—</span>';

            const removeBtnHtml = isReadOnly
                ? '<span class="hint">—</span>'
                : `
                    <button type="button" class="btn btn-secondary btn-sm kb-layout-remove-btn" data-kb-action="remove-row" title="Xóa dòng" aria-label="Xóa thư mục">
                        <i class="fa-solid fa-trash" aria-hidden="true"></i>
                    </button>
                `;

            return `
                <tr data-kb-row-index="${idx}" class="${norm.enabled ? '' : 'is-row-disabled'}">
                    <td>
                        <input type="text" class="code-font kb-layout-input" data-kb-field="path" value="${escapeHTML(norm.path)}" placeholder="docs, specs, hospital-be, ."${isReadOnly ? ' disabled' : ''}>
                    </td>
                    <td>
                        <select class="kb-layout-select" data-kb-field="layer"${isReadOnly ? ' disabled' : ''}>
                            ${layerOptionsHtml}
                        </select>
                    </td>
                    <td>
                        <input type="text" class="code-font kb-layout-input" data-kb-field="doc_group" value="${escapeHTML(norm.doc_group)}" placeholder="auto / 01-requirements / custom"${isReadOnly ? ' disabled' : ''}>
                    </td>
                    <td class="kb-col-center">
                        <input type="checkbox" class="kb-layout-checkbox" data-kb-field="enabled"${norm.enabled ? ' checked' : ''}${isReadOnly ? ' disabled' : ''} aria-label="Kích hoạt thư mục">
                    </td>
                    <td>${countsHtml}</td>
                    <td class="kb-col-center">${removeBtnHtml}</td>
                </tr>
            `;
        }).join('');
    }

    function addKbLayoutRow() {
        syncKbLayoutEntriesFromDom();
        const preserveDocFolders = Boolean(kbPreserveDocFolders ? kbPreserveDocFolders.checked : true);
        kbLayoutState.entries.push(normalizeKbLayoutEntryForUi({
            path: '',
            layer: 'source',
            doc_group: 'auto',
            custom_label: '',
            preserve_folder: preserveDocFolders,
            enabled: true
        }));
        renderKbLayoutTable();
        if (kbLayoutTableBody) {
            const inputs = kbLayoutTableBody.querySelectorAll('input[data-kb-field="path"]');
            const lastInput = inputs[inputs.length - 1];
            if (lastInput) lastInput.focus();
        }
    }

    function removeKbLayoutRow(rowIndex) {
        if (!Number.isInteger(rowIndex) || rowIndex < 0) return;
        syncKbLayoutEntriesFromDom();
        if (rowIndex >= kbLayoutState.entries.length) return;
        kbLayoutState.entries.splice(rowIndex, 1);
        renderKbLayoutTable();
    }

    async function loadKbLayout() {
        if (!kbLayoutPanel || PBWorkbench.isPortalOnly()) return;
        const { baseProject } = getProjectContext();
        if (!baseProject) return;

        const reqSeq = ++kbLayoutRequestSeq;
        if (kbLayoutStatusHint) {
            kbLayoutStatusHint.textContent = 'Đang tải cấu trúc KB...';
        }

        try {
            const params = new URLSearchParams({ project_id: baseProject });
            const res = await fetch(`/kb/layout?${params.toString()}`);
            if (!res.ok) throw new Error(await extractErrorMessage(res, 'Không thể tải cấu trúc KB.'));
            const data = await res.json();
            if (reqSeq !== kbLayoutRequestSeq) return;
            if (getProjectContext().baseProject !== baseProject) return;

            const returnedWs = typeof data.workspace_path === 'string' ? data.workspace_path.trim() : '';
            if (kbWorkspacePath) {
                if (returnedWs) {
                    kbWorkspacePath.value = returnedWs;
                    kbLastAutoWorkspacePath = returnedWs;
                } else if (kbLastAutoWorkspacePath && kbWorkspacePath.value.trim() === kbLastAutoWorkspacePath) {
                    kbWorkspacePath.value = '';
                    kbLastAutoWorkspacePath = '';
                }
            }

            const rawLayout = (data.kb_layout && typeof data.kb_layout === 'object') ? data.kb_layout : {};
            const hasSavedLayout = Object.keys(rawLayout).length > 0;
            const preserveDocFolders = typeof rawLayout.preserve_doc_folders === 'boolean'
                ? rawLayout.preserve_doc_folders
                : (hasSavedLayout && typeof data.strict_fixed_doc_folders === 'boolean'
                    ? !data.strict_fixed_doc_folders
                    : true);
            const skipHeavyOcr = typeof rawLayout.skip_heavy_ocr === 'boolean'
                ? rawLayout.skip_heavy_ocr
                : true;

            kbLayoutState = {
                project_id: baseProject,
                entries: Array.isArray(rawLayout.entries)
                    ? rawLayout.entries.map(normalizeKbLayoutEntryForUi)
                    : [],
                preserve_doc_folders: preserveDocFolders,
                skip_heavy_ocr: skipHeavyOcr,
                excluded_dirs: Array.isArray(rawLayout.excluded_dirs) ? rawLayout.excluded_dirs : [],
                max_doc_files: Number.isInteger(rawLayout.max_doc_files) ? rawLayout.max_doc_files : null,
                max_source_files: Number.isInteger(rawLayout.max_source_files) ? rawLayout.max_source_files : null
            };

            if (kbPreserveDocFolders) kbPreserveDocFolders.checked = preserveDocFolders;
            if (kbSkipHeavyOcr) kbSkipHeavyOcr.checked = skipHeavyOcr;

            renderKbLayoutTable();
            if (kbLayoutStatusHint) {
                kbLayoutStatusHint.textContent = kbLayoutState.entries.length
                    ? `Đã tải ${kbLayoutState.entries.length} mục mapping cho dự án ${baseProject}.`
                    : `Chưa lưu mapping tùy chỉnh cho dự án ${baseProject}.`;
            }
        } catch (err) {
            if (reqSeq !== kbLayoutRequestSeq) return;
            if (kbLayoutStatusHint) {
                kbLayoutStatusHint.textContent = `Lỗi tải cấu trúc KB: ${err.message}`;
            }
        }
    }

    async function autoDiscoverKbLayout() {
        const { baseProject } = getProjectContext();
        const workspacePathVal = (kbWorkspacePath?.value || '').trim();

        if (btnKbAutoDiscover) {
            btnKbAutoDiscover.disabled = true;
            btnKbAutoDiscover.innerHTML = '<i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> Đang quét...';
        }
        if (kbLayoutStatusHint) {
            kbLayoutStatusHint.textContent = 'Đang tự quét cấu trúc thư mục trên Server...';
        }

        try {
            const payload = { project_id: baseProject };
            if (workspacePathVal) payload.workspace_path = workspacePathVal;

            const res = await fetch('/kb/layout/auto-discover', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload)
            });
            if (!res.ok) throw new Error(await extractErrorMessage(res, 'Tự quét cấu trúc KB thất bại.'));
            const data = await res.json();
            if (getProjectContext().baseProject !== baseProject) return;

            if (kbWorkspacePath && typeof data.workspace_path === 'string' && data.workspace_path.trim()) {
                kbWorkspacePath.value = data.workspace_path.trim();
                kbLastAutoWorkspacePath = data.workspace_path.trim();
            }

            const disc = (data.discovered && typeof data.discovered === 'object') ? data.discovered : {};
            const entries = Array.isArray(disc.entries) ? disc.entries.map(normalizeKbLayoutEntryForUi) : [];
            const preserveDocFolders = kbPreserveDocFolders
                ? Boolean(kbPreserveDocFolders.checked)
                : (typeof disc.preserve_doc_folders === 'boolean' ? disc.preserve_doc_folders : true);
            const skipHeavyOcr = kbSkipHeavyOcr
                ? Boolean(kbSkipHeavyOcr.checked)
                : (typeof disc.skip_heavy_ocr === 'boolean' ? disc.skip_heavy_ocr : true);

            kbLayoutState = {
                project_id: baseProject,
                entries,
                preserve_doc_folders: preserveDocFolders,
                skip_heavy_ocr: skipHeavyOcr,
                excluded_dirs: Array.isArray(disc.excluded_dirs)
                    ? disc.excluded_dirs
                    : (Array.isArray(disc.pruned_dirs) ? disc.pruned_dirs : []),
                max_doc_files: Number.isInteger(disc.max_doc_files) ? disc.max_doc_files : kbLayoutState.max_doc_files,
                max_source_files: Number.isInteger(disc.max_source_files) ? disc.max_source_files : kbLayoutState.max_source_files
            };

            renderKbLayoutTable();
            const discMs = disc.discovery_ms ?? 0;
            const pruned = Array.isArray(disc.pruned_dirs) ? disc.pruned_dirs : [];
            if (kbLayoutStatusHint) {
                const prunedText = pruned.length ? ` · Tự loại trừ: ${pruned.slice(0, 5).join(', ')}` : '';
                kbLayoutStatusHint.textContent = `Đã quét ${entries.length} thư mục (${discMs}ms)${prunedText}. Nhấn "Lưu cấu trúc KB" để lưu.`;
            }
            showToast(`Đã tự quét ${entries.length} thư mục cho dự án ${baseProject} (${discMs}ms).`, 'success', 4000);
        } catch (err) {
            if (kbLayoutStatusHint) {
                kbLayoutStatusHint.textContent = `Lỗi tự quét: ${err.message}`;
            }
            showToast(`Tự quét cấu trúc KB thất bại: ${err.message}`, 'error');
        } finally {
            if (btnKbAutoDiscover) {
                btnKbAutoDiscover.disabled = false;
                btnKbAutoDiscover.innerHTML = '<i class="fa-solid fa-wand-magic-sparkles" aria-hidden="true"></i> Tự quét cấu trúc Server';
            }
        }
    }

    async function saveKbLayout() {
        const { baseProject } = getProjectContext();
        const syncedEntries = syncKbLayoutEntriesFromDom();
        const preserveDocFolders = Boolean(kbPreserveDocFolders ? kbPreserveDocFolders.checked : true);
        const skipHeavyOcr = Boolean(kbSkipHeavyOcr ? kbSkipHeavyOcr.checked : true);

        const countsByPath = new Map();
        syncedEntries.forEach((entry) => {
            if (entry.path) {
                countsByPath.set(entry.path, {
                    file_count: entry.file_count,
                    doc_count: entry.doc_count,
                    code_count: entry.code_count
                });
            }
        });

        const cleanedEntries = syncedEntries
            .filter((entry) => String(entry.path || '').trim() !== '')
            .map((entry) => ({
                path: String(entry.path).trim(),
                layer: entry.layer || 'source',
                doc_group: String(entry.doc_group || 'auto').trim() || 'auto',
                custom_label: String(entry.custom_label || '').trim(),
                preserve_folder: preserveDocFolders,
                enabled: entry.enabled !== false
            }));

        const kbLayoutPayload = {
            entries: cleanedEntries,
            preserve_doc_folders: preserveDocFolders,
            skip_heavy_ocr: skipHeavyOcr,
            excluded_dirs: Array.isArray(kbLayoutState.excluded_dirs) ? kbLayoutState.excluded_dirs : []
        };
        if (Number.isInteger(kbLayoutState.max_doc_files)) {
            kbLayoutPayload.max_doc_files = kbLayoutState.max_doc_files;
        }
        if (Number.isInteger(kbLayoutState.max_source_files)) {
            kbLayoutPayload.max_source_files = kbLayoutState.max_source_files;
        }

        if (btnKbSaveLayout) {
            btnKbSaveLayout.disabled = true;
            btnKbSaveLayout.innerHTML = '<i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> Đang lưu...';
        }

        try {
            const res = await fetch('/kb/layout', {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    project_id: baseProject,
                    kb_layout: kbLayoutPayload,
                    sync_doc_folder_mapping: true,
                    strict_fixed_doc_folders: !preserveDocFolders
                })
            });
            if (!res.ok) throw new Error(await extractErrorMessage(res, 'Lưu cấu trúc KB thất bại.'));
            const data = await res.json();
            if (getProjectContext().baseProject !== baseProject) return;
            const saved = (data.kb_layout && typeof data.kb_layout === 'object') ? data.kb_layout : kbLayoutPayload;

            kbLayoutState = {
                project_id: baseProject,
                entries: (Array.isArray(saved.entries) ? saved.entries : cleanedEntries).map((item) => {
                    const norm = normalizeKbLayoutEntryForUi(item);
                    const cachedCounts = countsByPath.get(norm.path);
                    if (cachedCounts && norm.file_count === null) {
                        norm.file_count = cachedCounts.file_count;
                        norm.doc_count = cachedCounts.doc_count;
                        norm.code_count = cachedCounts.code_count;
                    }
                    return norm;
                }),
                preserve_doc_folders: typeof saved.preserve_doc_folders === 'boolean' ? saved.preserve_doc_folders : preserveDocFolders,
                skip_heavy_ocr: typeof saved.skip_heavy_ocr === 'boolean' ? saved.skip_heavy_ocr : skipHeavyOcr,
                excluded_dirs: Array.isArray(saved.excluded_dirs) ? saved.excluded_dirs : kbLayoutState.excluded_dirs,
                max_doc_files: Number.isInteger(saved.max_doc_files) ? saved.max_doc_files : kbLayoutState.max_doc_files,
                max_source_files: Number.isInteger(saved.max_source_files) ? saved.max_source_files : kbLayoutState.max_source_files
            };

            if (kbPreserveDocFolders) kbPreserveDocFolders.checked = kbLayoutState.preserve_doc_folders;
            if (kbSkipHeavyOcr) kbSkipHeavyOcr.checked = kbLayoutState.skip_heavy_ocr;
            renderKbLayoutTable();

            if (kbLayoutStatusHint) {
                kbLayoutStatusHint.textContent = `Đã lưu ${kbLayoutState.entries.length} thư mục mapping cho dự án ${baseProject}.`;
            }
            showToast(`Đã lưu cấu trúc tầng KB (${kbLayoutState.entries.length} mục).`, 'success', 3500);
        } catch (err) {
            if (kbLayoutStatusHint) {
                kbLayoutStatusHint.textContent = `Lỗi lưu cấu trúc KB: ${err.message}`;
            }
            showToast(`Lưu cấu trúc KB thất bại: ${err.message}`, 'error');
        } finally {
            if (btnKbSaveLayout) {
                btnKbSaveLayout.disabled = false;
                btnKbSaveLayout.innerHTML = '<i class="fa-solid fa-floppy-disk" aria-hidden="true"></i> Lưu cấu trúc KB';
            }
        }
    }

    function countKbMetricListOrNum(val) {
        if (Array.isArray(val)) return val.length;
        const n = Number(val);
        return Number.isFinite(n) && n > 0 ? n : 0;
    }

    function formatKbBuildSummary(data, jobMeta = null) {
        const payload = (data && typeof data === 'object') ? data : {};
        const cov = (payload.coverage && typeof payload.coverage === 'object') ? payload.coverage : {};
        const timeoutSkipped = countKbMetricListOrNum(payload.skipped_timeout_files);
        const ocrSkipped = countKbMetricListOrNum(payload.ocr_skipped_files);
        const projLabel = payload.project_id || jobMeta?.project_id || getProjectContext().baseProject;
        const branchLabel = payload.branch || jobMeta?.branch || 'main';
        const lines = [
            `Status: ${payload.status || jobMeta?.status || 'completed'} (${projLabel}:${branchLabel})`,
            `Source Scanned: ${payload.source_files_scanned ?? 0} | Doc Scanned: ${payload.doc_files_scanned ?? 0} | Doc Chunks: ${payload.total_chunks ?? 0} | Cross-Edges: ${payload.total_cross_edges ?? 0} | Drift Count: ${payload.drift_count ?? 0}`,
            `Documented Symbols: ${cov.documented_pct ?? 0}% | Manifest: ${payload.manifest_path || 'N/A'}`
        ];
        if (timeoutSkipped > 0 || ocrSkipped > 0) {
            lines.push(`Skipped Notices: timeout_files=${timeoutSkipped} | ocr_skipped_files=${ocrSkipped}`);
        }
        lines.push('---', JSON.stringify(payload, null, 2));
        return lines.join('\n');
    }

    function hasActiveKbBuildJobs() {
        for (const job of kbBuildJobsState.values()) {
            if (job && !KB_BUILD_TERMINAL_STATUSES.has(String(job.status || '').toLowerCase())) {
                return true;
            }
        }
        return false;
    }

    function stopKbBuildJobPolling({ clearJobs = false } = {}) {
        if (kbBuildPollTimer) {
            window.clearInterval(kbBuildPollTimer);
            kbBuildPollTimer = null;
        }
        kbBuildPollInFlight = false;
        if (clearJobs) {
            kbBuildJobsState.clear();
            renderKbBuildJobsBar();
        }
    }

    function bindKbBuildLifecycleListeners() {
        if (kbBuildLifecycleBound) return;
        kbBuildLifecycleBound = true;

        document.addEventListener('visibilitychange', () => {
            if (document.hidden) {
                stopKbBuildJobPolling({ clearJobs: false });
            } else if (isInitialized && currentAccount && !PBWorkbench.isPortalOnly() && hasActiveKbBuildJobs()) {
                startKbBuildJobPolling({ immediate: true });
            }
        });

        window.addEventListener('pagehide', () => {
            stopKbBuildJobPolling({ clearJobs: false });
        });
    }

    function startKbBuildJobPolling({ immediate = false } = {}) {
        bindKbBuildLifecycleListeners();
        if (document.hidden || !hasActiveKbBuildJobs()) return;
        if (immediate) {
            pollActiveKbBuildJobs();
        }
        if (kbBuildPollTimer) return;
        kbBuildPollTimer = window.setInterval(() => {
            pollActiveKbBuildJobs();
        }, 1200);
    }

    function renderKbBuildJobsBar() {
        if (!kbBuildJobsBar) return;
        const jobs = Array.from(kbBuildJobsState.values()).sort(
            (a, b) => Number(b?.created_at || 0) - Number(a?.created_at || 0)
        );
        if (!jobs.length) {
            kbBuildJobsBar.hidden = true;
            kbBuildJobsBar.innerHTML = '';
            return;
        }

        const isReadOnly = userRole === 'reader';
        kbBuildJobsBar.hidden = false;
        kbBuildJobsBar.innerHTML = jobs.map((job) => {
            const status = String(job.status || 'queued').toLowerCase();
            const rawPct = Number(job.progress ?? (status === 'completed' ? 100 : 0));
            const pct = Number.isFinite(rawPct) ? Math.max(0, Math.min(100, Math.round(rawPct))) : 0;
            const isTerminal = KB_BUILD_TERMINAL_STATUSES.has(status);
            const phaseLabel = String(job.phase || status || 'running');
            const msgText = String(job.message || (status === 'failed' ? (job.error || 'KB build failed.') : 'Đang xử lý...'));
            const shortId = String(job.job_id || '').slice(0, 14);
            const branchText = String(job.branch || 'main');

            let statusText = status;
            if (status === 'queued') statusText = 'Đang chờ';
            else if (status === 'running') statusText = 'Đang build';
            else if (status === 'cancelling') statusText = 'Đang dừng...';
            else if (status === 'completed') statusText = 'Hoàn tất';
            else if (status === 'cancelled') statusText = 'Đã hủy';
            else if (status === 'failed') statusText = 'Thất bại';

            const actionBtnHtml = isTerminal
                ? `<button type="button" class="btn btn-secondary btn-sm kb-job-dismiss-btn" data-kb-job-action="dismiss" data-job-id="${escapeHTML(job.job_id || '')}">Đóng</button>`
                : (isReadOnly
                    ? ''
                    : `<button type="button" class="btn btn-secondary btn-sm kb-job-cancel-btn" data-kb-job-action="cancel" data-job-id="${escapeHTML(job.job_id || '')}"${status === 'cancelling' ? ' disabled' : ''}>Dừng (Cancel)</button>`);

            const errBanner = (status === 'failed' && job.error && job.error !== msgText)
                ? `<div class="kb-job-error-detail">${escapeHTML(String(job.error))}</div>`
                : '';

            return `
                <div class="kb-job-card is-status-${escapeHTML(status)}" data-job-id="${escapeHTML(job.job_id || '')}">
                    <div class="kb-job-header">
                        <div class="kb-job-title-group">
                            <span class="kb-job-status-pill is-status-${escapeHTML(status)}">${escapeHTML(statusText)}</span>
                            <span class="kb-job-phase-badge code-font">${escapeHTML(phaseLabel)}</span>
                            <span class="kb-job-meta code-font">${escapeHTML(branchText)} · ${escapeHTML(shortId)}</span>
                        </div>
                        <div class="kb-job-actions-group">
                            <span class="kb-job-pct mono-num">${pct}%</span>
                            ${actionBtnHtml}
                        </div>
                    </div>
                    <div class="kb-job-progress-track" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${pct}">
                        <div class="kb-job-progress-fill is-status-${escapeHTML(status)}" style="width:${pct}%"></div>
                    </div>
                    <div class="kb-job-message">${escapeHTML(msgText)}</div>
                    ${errBanner}
                </div>
            `;
        }).join('');
    }

    function handleKbBuildJobTerminal(job) {
        if (!job || !job.job_id || kbBuildNotifiedTerminalJobs.has(job.job_id)) return;
        kbBuildNotifiedTerminalJobs.add(job.job_id);
        const status = String(job.status || '').toLowerCase();

        if (status === 'completed') {
            const resData = (job.result && typeof job.result === 'object') ? job.result : {};
            if (kbBuildResult) {
                kbBuildResult.textContent = formatKbBuildSummary(resData, job);
            }
            loadKbCoverage();
            if ((kbTraceTarget?.value || '').trim()) {
                runKbTrace();
            }

            const srcScanned = resData.source_files_scanned ?? 0;
            const docScanned = resData.doc_files_scanned ?? 0;
            const crossEdges = resData.total_cross_edges ?? 0;
            const timeoutSkipped = countKbMetricListOrNum(resData.skipped_timeout_files);
            const ocrSkipped = countKbMetricListOrNum(resData.ocr_skipped_files);
            const notices = [];
            if (timeoutSkipped > 0) notices.push(`${timeoutSkipped} file quá giờ bỏ qua`);
            if (ocrSkipped > 0) notices.push(`${ocrSkipped} ảnh bỏ qua OCR nặng`);
            const noticePart = notices.length ? ` (${notices.join(', ')})` : '';
            showToast(
                `Build KB hoàn tất: ${srcScanned} source · ${docScanned} docs · ${crossEdges} cross-edges${noticePart}.`,
                'success',
                6000
            );
        } else if (status === 'cancelled') {
            const cancelMsg = job.message || 'Đã dừng tác vụ Build KB.';
            if (kbBuildResult) kbBuildResult.textContent = cancelMsg;
            showToast(cancelMsg, 'warning', 4500);
        } else if (status === 'failed') {
            const errMsg = job.error || job.message || 'Knowledge base build failed.';
            if (kbBuildResult) kbBuildResult.textContent = `Error: ${errMsg}`;
            showToast(`Build KB thất bại: ${errMsg}`, 'error', 6000);
        }
    }

    async function pollActiveKbBuildJobs() {
        if (kbBuildPollInFlight || document.hidden) return;
        const activeProj = getProjectContext().baseProject;
        const activeJobs = Array.from(kbBuildJobsState.values()).filter(
            (job) => job && job.project_id === activeProj && !KB_BUILD_TERMINAL_STATUSES.has(String(job.status || '').toLowerCase())
        );
        if (!activeJobs.length) {
            stopKbBuildJobPolling({ clearJobs: false });
            return;
        }

        kbBuildPollInFlight = true;
        try {
            await Promise.all(activeJobs.map(async (job) => {
                const targetProj = job.project_id || activeProj;
                try {
                    const params = new URLSearchParams({ project_id: targetProj });
                    const res = await fetch(`/kb/build/jobs/${encodeURIComponent(job.job_id)}?${params.toString()}`);
                    if (!res.ok) {
                        if (res.status === 404) {
                            const missingJob = {
                                ...job,
                                status: 'failed',
                                phase: 'not_found',
                                message: 'Không tìm thấy tác vụ build trên server.',
                                error: 'Job not found (404)'
                            };
                            if (getProjectContext().baseProject === targetProj) {
                                kbBuildJobsState.set(job.job_id, missingJob);
                                handleKbBuildJobTerminal(missingJob);
                            }
                        }
                        return;
                    }
                    const updated = await res.json();
                    if (getProjectContext().baseProject !== targetProj) return;
                    kbBuildJobsState.set(updated.job_id, updated);
                    if (KB_BUILD_TERMINAL_STATUSES.has(String(updated.status || '').toLowerCase())) {
                        handleKbBuildJobTerminal(updated);
                    }
                } catch (pollErr) {
                    console.warn('KB build job poll warning:', pollErr);
                }
            }));

            renderKbBuildJobsBar();
            if (!hasActiveKbBuildJobs()) {
                stopKbBuildJobPolling({ clearJobs: false });
            }
        } finally {
            kbBuildPollInFlight = false;
        }
    }

    async function loadKbBuildJobs() {
        if (!kbBuildJobsBar || PBWorkbench.isPortalOnly()) return;
        const { baseProject } = getProjectContext();
        if (!baseProject) return;

        const reqSeq = ++kbBuildJobsRequestSeq;
        try {
            const params = new URLSearchParams({ project_id: baseProject, limit: '10' });
            const res = await fetch(`/kb/build/jobs?${params.toString()}`);
            if (!res.ok) return;
            const data = await res.json();
            if (reqSeq !== kbBuildJobsRequestSeq) return;
            if (getProjectContext().baseProject !== baseProject) return;

            if (kbBuildJobsProjectId !== baseProject) {
                kbBuildJobsState.clear();
                kbBuildJobsProjectId = baseProject;
            }

            const jobsList = Array.isArray(data.jobs) ? data.jobs : [];
            const activeFetched = jobsList.filter((j) => !KB_BUILD_TERMINAL_STATUSES.has(String(j?.status || '').toLowerCase()));
            const terminalFetched = jobsList.filter((j) => KB_BUILD_TERMINAL_STATUSES.has(String(j?.status || '').toLowerCase())).slice(0, 2);

            [...activeFetched, ...terminalFetched].forEach((job) => {
                if (!job || !job.job_id) return;
                if (KB_BUILD_TERMINAL_STATUSES.has(String(job.status || '').toLowerCase())) {
                    kbBuildNotifiedTerminalJobs.add(job.job_id);
                }
                kbBuildJobsState.set(job.job_id, job);
            });

            renderKbBuildJobsBar();
            if (hasActiveKbBuildJobs()) {
                startKbBuildJobPolling({ immediate: false });
            }
        } catch (err) {
            console.warn('Failed to load KB build jobs:', err);
        }
    }

    async function cancelKbBuildJob(jobId) {
        const job = kbBuildJobsState.get(jobId);
        const targetProj = job?.project_id || getProjectContext().baseProject;
        if (job) {
            kbBuildJobsState.set(jobId, {
                ...job,
                status: 'cancelling',
                phase: 'cancelling',
                message: 'Đang gửi yêu cầu dừng tác vụ...'
            });
            renderKbBuildJobsBar();
        }
        try {
            const params = new URLSearchParams({ project_id: targetProj });
            const res = await fetch(`/kb/build/jobs/${encodeURIComponent(jobId)}/cancel?${params.toString()}`, {
                method: 'POST'
            });
            if (!res.ok) throw new Error(await extractErrorMessage(res, 'Không thể dừng tác vụ Build KB.'));
            const updated = await res.json();
            if (getProjectContext().baseProject === targetProj) {
                kbBuildJobsState.set(updated.job_id || jobId, updated);
                renderKbBuildJobsBar();
                if (KB_BUILD_TERMINAL_STATUSES.has(String(updated.status || '').toLowerCase())) {
                    handleKbBuildJobTerminal(updated);
                } else {
                    startKbBuildJobPolling({ immediate: false });
                }
            }
            showToast('Đã gửi yêu cầu dừng Build KB.', 'info', 3000);
        } catch (err) {
            showToast(`Không thể dừng Build KB: ${err.message}`, 'error');
            pollActiveKbBuildJobs();
        }
    }

    function dismissKbBuildJob(jobId) {
        kbBuildJobsState.delete(jobId);
        renderKbBuildJobsBar();
    }

    async function buildCompleteKb() {
        const { baseProject, branch } = getProjectContext();
        const workspacePath = (kbWorkspacePath?.value || '').trim() || '.';
        const targetBranch = (kbBranchInput?.value || '').trim() || branch || 'main';
        const device = kbDeviceSelect ? kbDeviceSelect.value : 'auto';
        const workers = Math.max(1, parseInt(kbWorkersInput?.value || '4', 10) || 4);
        const skipHeavyOcr = Boolean(kbSkipHeavyOcr ? kbSkipHeavyOcr.checked : true);

        if (btnRunBuildKb) {
            btnRunBuildKb.disabled = true;
            btnRunBuildKb.innerHTML = '<i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> Starting KB Build...';
        }
        if (kbBuildResult) {
            kbBuildResult.textContent = 'Submitting background Knowledge Base build job...';
        }

        try {
            const res = await fetch('/kb/build', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    project_id: baseProject,
                    branch: targetBranch,
                    workspace_path: workspacePath,
                    device,
                    workers,
                    background: true,
                    skip_heavy_ocr: skipHeavyOcr
                })
            });
            if (!res.ok) throw new Error(await extractErrorMessage(res, 'KB build failed.'));
            const data = await res.json();

            if (res.status === 202 || data.job_id) {
                kbBuildJobsProjectId = baseProject;
                const jobEntry = {
                    job_id: data.job_id,
                    project_id: data.project_id || baseProject,
                    branch: data.branch || targetBranch,
                    status: data.status || 'queued',
                    progress: Number(data.progress ?? 0),
                    phase: data.phase || 'queued',
                    message: data.message || 'Queued knowledge base build.',
                    created_at: Date.now()
                };
                kbBuildJobsState.set(jobEntry.job_id, jobEntry);
                renderKbBuildJobsBar();
                if (kbBuildResult) {
                    kbBuildResult.textContent = `Background KB build started (Job: ${jobEntry.job_id}, Branch: ${jobEntry.branch}). Bạn có thể tiếp tục làm việc trong lúc hệ thống xử lý.`;
                }
                showToast(`Đã khởi chạy Build KB nền (${jobEntry.branch}).`, 'info', 3500);
                startKbBuildJobPolling({ immediate: false });
            } else {
                if (kbBuildResult) {
                    kbBuildResult.textContent = formatKbBuildSummary(data);
                }
                loadKbCoverage();
                if ((kbTraceTarget?.value || '').trim()) {
                    runKbTrace();
                }
                const srcScanned = data.source_files_scanned ?? 0;
                const docScanned = data.doc_files_scanned ?? 0;
                const crossEdges = data.total_cross_edges ?? 0;
                const timeoutSkipped = countKbMetricListOrNum(data.skipped_timeout_files);
                const ocrSkipped = countKbMetricListOrNum(data.ocr_skipped_files);
                const notices = [];
                if (timeoutSkipped > 0) notices.push(`${timeoutSkipped} file quá giờ bỏ qua`);
                if (ocrSkipped > 0) notices.push(`${ocrSkipped} ảnh bỏ qua OCR nặng`);
                const noticePart = notices.length ? ` (${notices.join(', ')})` : '';
                showToast(
                    `Build KB hoàn tất: ${srcScanned} source · ${docScanned} docs · ${crossEdges} cross-edges${noticePart}.`,
                    'success',
                    6000
                );
            }
        } catch (err) {
            if (kbBuildResult) kbBuildResult.textContent = `Error: ${err.message}`;
            showToast('KB build failed: ' + err.message, 'error');
        } finally {
            if (btnRunBuildKb) {
                btnRunBuildKb.disabled = false;
                btnRunBuildKb.innerHTML = '<i class="fa-solid fa-play" aria-hidden="true"></i> Build Complete KB';
            }
        }
    }

    async function loadKbCoverage() {
        if (!kbCoveragePanel) return;
        const { baseProject, branch } = getProjectContext();
        const targetBranch = (kbBranchInput?.value || '').trim() || branch || 'main';
        const workspacePath = (kbWorkspacePath?.value || '').trim() || '.';

        kbCoveragePanel.innerHTML = '<div class="loader"><i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> Computing KB coverage...</div>';

        try {
            const params = new URLSearchParams({
                project_id: baseProject,
                branch: targetBranch,
                workspace_path: workspacePath
            });
            const res = await fetch(`/kb/coverage?${params.toString()}`);
            if (!res.ok) throw new Error(await extractErrorMessage(res, 'Failed to fetch KB coverage.'));
            const cov = await res.json();

            const undocumented = cov.undocumented_key_symbols || cov.undocumented_symbols_list || cov.key_symbols || [];
            const driftItems = cov.drift_items || [];

            kbCoveragePanel.innerHTML = `
                <div class="hardware-summary-grid">
                    <div class="telemetry-kv">
                        <span class="telemetry-k">Documented Symbols</span>
                        <span class="telemetry-v mono-num">${cov.documented_symbols ?? 0} / ${cov.total_symbols ?? 0} (${round(cov.documented_pct, 1)}%)</span>
                    </div>
                    <div class="telemetry-kv">
                        <span class="telemetry-k">Inferred / Undocumented</span>
                        <span class="telemetry-v mono-num">${round(cov.inferred_pct, 1)}% inferred · ${round(cov.undocumented_pct, 1)}% undocumented</span>
                    </div>
                    <div class="telemetry-kv">
                        <span class="telemetry-k">API &amp; MCP Coverage</span>
                        <span class="telemetry-v mono-num">API: ${round(cov.api_coverage_pct, 1)}% · MCP: ${round(cov.mcp_coverage_pct, 1)}%</span>
                    </div>
                    <div class="telemetry-kv">
                        <span class="telemetry-k">Test Links &amp; Cross Edges</span>
                        <span class="telemetry-v mono-num">${round(cov.test_linked_pct, 1)}% tested · ${cov.cross_domain_edges ?? 0} edges · ${cov.total_doc_chunks ?? 0} chunks</span>
                    </div>
                </div>
                ${Array.isArray(undocumented) && undocumented.length > 0 ? `
                    <div class="section-spacer-sm">
                        <div class="field-group-label">Top Undocumented Key Symbols (${undocumented.length})</div>
                        <div class="tags-cloud" style="margin-top:0.35rem;">
                            ${undocumented.slice(0, 12).map(s => {
                                const symLabel = (s && typeof s === 'object')
                                    ? (s.label || s.name || s.qualified_name || s.id || toDisplayText(s))
                                    : toDisplayText(s);
                                const symFile = (s && typeof s === 'object' && s.source_file) ? ` (${s.source_file})` : '';
                                return `<span class="tag" title="${escapeHTML(symFile.trim())}">${escapeHTML(symLabel)}</span>`;
                            }).join('')}
                        </div>
                    </div>
                ` : ''}
                ${driftItems.length > 0 ? `
                    <div class="section-spacer-sm">
                        <div class="field-group-label">Stale Drift Warnings (${driftItems.length})</div>
                        ${driftItems.slice(0, 6).map(d => `
                            <div class="telemetry-kv" style="margin-top:0.35rem;">
                                <span class="telemetry-k">${escapeHTML(d.drift_type || 'drift')} (${escapeHTML(d.severity || 'warn')})</span>
                                <span class="telemetry-v">${escapeHTML(d.detail || d.symbol_id || '')}</span>
                            </div>
                        `).join('')}
                    </div>
                ` : '<div class="placeholder-item" style="margin-top:0.5rem;">No stale doc-to-code drift detected.</div>'}
            `;
        } catch (err) {
            kbCoveragePanel.innerHTML = `<div class="error-msg" style="display:block;">${escapeHTML(err.message)}</div>`;
        }
    }

    async function runKbTrace() {
        const target = (kbTraceTarget?.value || '').trim();
        if (!target) {
            showToast('Enter a symbol name, file path, or document title to trace.', 'warning');
            return;
        }
        if (!kbTraceResults) return;

        const { baseProject, branch } = getProjectContext();
        const targetBranch = (kbBranchInput?.value || '').trim() || branch || 'main';
        const workspacePath = (kbWorkspacePath?.value || '').trim() || '.';

        kbTraceResults.innerHTML = '<div class="loader"><i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> Tracing cross-layer links...</div>';

        try {
            const params = new URLSearchParams({
                target,
                project_id: baseProject,
                branch: targetBranch,
                workspace_path: workspacePath
            });
            const res = await fetch(`/kb/trace?${params.toString()}`);
            if (!res.ok) throw new Error(await extractErrorMessage(res, 'Traceability lookup failed.'));
            const data = await res.json();

            const statusBadge = data.coverage_status === 'documented'
                ? 'success'
                : (data.coverage_status === 'inferred' ? 'warning' : 'danger');

            const codeNodes = data.code_nodes || data.linked_code || [];
            const docChunks = data.doc_chunks || data.linked_docs || [];
            const tests = data.tests || data.linked_tests || [];
            const endpoints = data.linked_endpoints || [];
            const callers = data.callers || [];
            const callees = data.callees || [];

            kbTraceResults.innerHTML = `
                <div class="card-header-action" style="margin-bottom:0.75rem;">
                    <strong>Query: <code class="code-font">${escapeHTML(data.query || target)}</code></strong>
                    <span class="status-tag ${statusBadge}">${escapeHTML(data.coverage_status || 'unknown')}</span>
                </div>
                <div class="two-col-grid">
                    <div class="telemetry-kv">
                        <span class="telemetry-k">Code Symbols (${codeNodes.length})</span>
                        <div class="telemetry-v">${codeNodes.length ? codeNodes.map(n => `<div><code class="code-font">${escapeHTML((n && typeof n === 'object') ? (n.label || n.name || n.qualified_name || n.id || toDisplayText(n)) : n)}</code> <span class="hint">${escapeHTML((n && typeof n === 'object') ? (n.source_file || n.file_path || '') : '')}</span></div>`).join('') : '<span class="placeholder-item">No matching code symbols</span>'}</div>
                    </div>
                    <div class="telemetry-kv">
                        <span class="telemetry-k">Linked Docs (${docChunks.length})</span>
                        <div class="telemetry-v">${docChunks.length ? docChunks.map(c => `<div><strong>${escapeHTML((c && typeof c === 'object') ? (c.heading_breadcrumb || c.title || c.doc_path || c.chunk_id || c.id || toDisplayText(c)) : c)}</strong><div class="hint">${escapeHTML((c && typeof c === 'object') ? String(c.snippet || c.content || '').slice(0, 140) : '')}</div></div>`).join('') : '<span class="placeholder-item">No linked document chunks</span>'}</div>
                    </div>
                    <div class="telemetry-kv">
                        <span class="telemetry-k">Linked Tests (${tests.length})</span>
                        <div class="telemetry-v">${tests.length ? tests.map(t => `<div><code class="code-font">${escapeHTML((t && typeof t === 'object') ? (t.label || t.name || t.title || t.id || toDisplayText(t)) : t)}</code></div>`).join('') : '<span class="placeholder-item">No linked tests</span>'}</div>
                    </div>
                    <div class="telemetry-kv">
                        <span class="telemetry-k">Callers (${callers.length}) &amp; Callees (${callees.length})${endpoints.length ? ` · Endpoints (${endpoints.length})` : ''}</span>
                        <div class="telemetry-v">
                            ${callers.length ? `<div>Callers: ${callers.map(c => `<code class="code-font">${escapeHTML((c && typeof c === 'object') ? (c.label || c.name || c.qualified_name || c.id || toDisplayText(c)) : c)}</code>`).join(', ')}</div>` : ''}
                            ${callees.length ? `<div>Callees: ${callees.map(c => `<code class="code-font">${escapeHTML((c && typeof c === 'object') ? (c.label || c.name || c.qualified_name || c.id || toDisplayText(c)) : c)}</code>`).join(', ')}</div>` : ''}
                            ${endpoints.length ? `<div>Endpoints: ${endpoints.map(ep => `<code class="code-font">${escapeHTML((ep && typeof ep === 'object') ? (ep.label || ep.path || ep.name || ep.id || toDisplayText(ep)) : ep)}</code>`).join(', ')}</div>` : ''}
                            ${!callers.length && !callees.length && !endpoints.length ? '<span class="placeholder-item">No call-graph edges resolved</span>' : ''}
                        </div>
                    </div>
                </div>
            `;
        } catch (err) {
            kbTraceResults.innerHTML = `<div class="error-msg" style="display:block;">${escapeHTML(err.message)}</div>`;
        }
    }

    // =========================================================================
    // 20. My Profile, Personal API Keys & Active Sessions (All Roles)
    // =========================================================================
    async function loadProfileView() {
        await Promise.all([loadMyProfile(), loadPersonalApiKeys(), loadActiveSessions()]);
    }

    async function loadMyProfile() {
        try {
            const res = await fetch('/auth/me');
            if (!res.ok) throw new Error(await extractErrorMessage(res, 'Failed to load profile.'));
            const data = await res.json();
            const acc = data.account || {};
            currentAccount = acc;
            updateSeedSecurityBanner(acc);

            if (profileUsername) profileUsername.value = acc.username || '';
            if (profileDisplayName) profileDisplayName.value = acc.display_name || '';
            if (profileEmail) profileEmail.value = acc.email || '';
            if (profileAllowedProjects) profileAllowedProjects.value = acc.allowed_projects || '*';
            if (profileRoleBadge) {
                const roleStr = toDisplayText(acc.role, 'reader');
                profileRoleBadge.textContent = roleStr;
                profileRoleBadge.className = `account-role-badge ${escapeHTML(roleStr)}`;
            }

            if (apiKeyRoleScope) {
                const roleRank = { reader: 1, collaborator: 2, admin: 3 };
                const maxRank = roleRank[acc.role] || 1;
                Array.from(apiKeyRoleScope.options).forEach(opt => {
                    if (!opt.value) return;
                    opt.disabled = (roleRank[opt.value] || 1) > maxRank;
                });
            }
        } catch (err) {
            showToast(err.message, 'error');
        }
    }

    async function saveMyProfile(e) {
        e.preventDefault();
        if (btnSaveProfile) btnSaveProfile.disabled = true;
        try {
            const res = await fetch('/auth/me', {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    display_name: (profileDisplayName?.value || '').trim(),
                    email: (profileEmail?.value || '').trim()
                })
            });
            if (!res.ok) throw new Error(await extractErrorMessage(res, 'Failed to update profile.'));
            const data = await res.json();
            const acc = data.account || {};
            currentAccount = acc;
            if (userProfileName) userProfileName.textContent = toDisplayText(acc.display_name || acc.username, '');
            if (userAvatarInitials) userAvatarInitials.textContent = computeInitials(acc);
            showToast('Profile updated.', 'success');
        } catch (err) {
            showToast(err.message, 'error');
        } finally {
            if (btnSaveProfile) btnSaveProfile.disabled = false;
        }
    }

    async function submitChangePassword(e) {
        e.preventDefault();
        if (!syncFieldValidationState(newPasswordInput, true)) return;

        const current_password = currentPasswordInput ? currentPasswordInput.value : '';
        const new_password = newPasswordInput ? newPasswordInput.value : '';
        const revoke_other_sessions = Boolean(revokeOtherSessionsCheck?.checked);

        if (btnChangePassword) btnChangePassword.disabled = true;
        try {
            const res = await fetch('/auth/change-password', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    current_password: current_password || null,
                    new_password,
                    revoke_other_sessions
                })
            });
            if (!res.ok) throw new Error(await extractErrorMessage(res, 'Failed to update password.'));

            if (currentPasswordInput) currentPasswordInput.value = '';
            if (newPasswordInput) {
                newPasswordInput.value = '';
                newPasswordInput.dataset.interacted = 'false';
                newPasswordInput.classList.remove('user-invalid-fallback');
                newPasswordInput.setAttribute('aria-invalid', 'false');
            }
            if (currentAccount) {
                currentAccount.has_password = true;
                updateSeedSecurityBanner(currentAccount);
            }
            showToast('Password updated successfully.', 'success');
            await loadActiveSessions();
        } catch (err) {
            showToast(err.message, 'error');
        } finally {
            if (btnChangePassword) btnChangePassword.disabled = false;
        }
    }

    async function loadPersonalApiKeys() {
        if (!personalApiKeysList) return;
        try {
            const res = await fetch('/auth/api-keys');
            if (!res.ok) throw new Error(await extractErrorMessage(res, 'Failed to load API keys.'));
            const data = await res.json();
            const keys = data.api_keys || [];

            personalApiKeysList.innerHTML = '';
            if (keys.length === 0) {
                personalApiKeysList.innerHTML = '<tr><td colspan="7" class="placeholder-item">No personal API keys created yet.</td></tr>';
                return;
            }

            keys.forEach(k => {
                const tr = document.createElement('tr');
                const expStr = formatEpochTimestamp(k.expires_at, 'Never', true);
                const lastUsedStr = formatEpochTimestamp(k.last_used_at, 'Never');
                const revoked = Boolean(k.revoked_at);

                tr.innerHTML = `
                    <th>${escapeHTML(k.name)} ${revoked ? '<span class="status-tag danger">Revoked</span>' : ''}</th>
                    <td class="code-font">${escapeHTML(k.key_prefix || 'pb_pat_...')}</td>
                    <td><span class="account-role-badge ${escapeHTML(k.role_scope || 'reader')}">${escapeHTML(k.role_scope || 'inherit')}</span></td>
                    <td class="code-font">${escapeHTML(k.allowed_projects || '*')}</td>
                    <td class="mono-num">${escapeHTML(expStr)}</td>
                    <td class="mono-num">${escapeHTML(lastUsedStr)}</td>
                    <td>
                        ${revoked ? '<span class="hint">Revoked</span>' : `<button type="button" class="btn btn-danger btn-sm btn-revoke-pat"><i class="fa-solid fa-ban" aria-hidden="true"></i> Revoke</button>`}
                    </td>
                `;

                const revokeBtn = tr.querySelector('.btn-revoke-pat');
                if (revokeBtn) {
                    revokeBtn.addEventListener('click', () => revokePersonalApiKey(k.key_id, k.name));
                }
                personalApiKeysList.appendChild(tr);
            });
        } catch (err) {
            personalApiKeysList.innerHTML = `<tr><td colspan="7" class="error-msg" style="display:table-cell;">${escapeHTML(err.message)}</td></tr>`;
        }
    }

    async function submitCreateApiKey(e) {
        e.preventDefault();
        const name = (apiKeyName?.value || '').trim();
        if (!name) {
            showToast('API key label is required.', 'warning');
            return;
        }
        const rawDays = parseInt(apiKeyExpiryDays?.value || '', 10);
        const expires_in_days = Number.isFinite(rawDays) && rawDays > 0 ? rawDays : null;
        const role_scope = (apiKeyRoleScope?.value || '').trim() || null;
        const allowed_projects = (apiKeyAllowedProjects?.value || '*').trim() || '*';
        const allowed_tools = (apiKeyAllowedTools?.value || '*').trim() || '*';

        if (btnCreateApiKey) btnCreateApiKey.disabled = true;
        try {
            const res = await fetch('/auth/api-keys', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    name,
                    expires_in_days,
                    role_scope,
                    allowed_projects,
                    allowed_tools
                })
            });
            if (!res.ok) throw new Error(await extractErrorMessage(res, 'Failed to mint API key.'));
            const data = await res.json();

            createApiKeyForm?.reset();
            if (apiKeyExpiryDays) apiKeyExpiryDays.value = '90';
            if (apiKeyAllowedProjects) apiKeyAllowedProjects.value = '*';
            if (apiKeyAllowedTools) apiKeyAllowedTools.value = '*';

            await loadPersonalApiKeys();
            showSecretReveal({
                title: `Personal API Key: ${name}`,
                subtitle: 'Copy this Personal Access Token (pb_pat_...) now. For your security, the raw token is never displayed again.',
                secret: data.api_key || ''
            });
        } catch (err) {
            showToast(err.message, 'error');
        } finally {
            if (btnCreateApiKey) btnCreateApiKey.disabled = false;
        }
    }

    async function revokePersonalApiKey(keyId, keyName) {
        const ok = await confirmAction({
            title: 'Revoke Personal API Key',
            message: `Revoke key '${keyName}'? Any CI pipeline or IDE MCP client using this key will immediately lose access.`,
            confirmLabel: 'Revoke Key',
            danger: true
        });
        if (!ok) return;

        try {
            const res = await fetch(`/auth/api-keys/${encodeURIComponent(keyId)}`, { method: 'DELETE' });
            if (!res.ok) throw new Error(await extractErrorMessage(res, 'Failed to revoke API key.'));
            showToast(`Revoked API key '${keyName}'.`, 'success');
            await loadPersonalApiKeys();
        } catch (err) {
            showToast(err.message, 'error');
        }
    }

    async function loadActiveSessions() {
        if (!activeSessionsList) return;
        activeSessionsList.innerHTML = '<div class="loader"><i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> Loading sessions...</div>';

        try {
            const res = await fetch('/auth/sessions');
            if (!res.ok) throw new Error(await extractErrorMessage(res, 'Failed to load sessions.'));
            const data = await res.json();
            const sessions = data.sessions || [];

            activeSessionsList.innerHTML = '';
            if (sessions.length === 0) {
                activeSessionsList.innerHTML = '<div class="placeholder-item">No active login sessions found.</div>';
                return;
            }

            sessions.forEach(s => {
                const item = document.createElement('div');
                item.className = 'account-item';
                const createdStr = formatEpochTimestamp(s.created_at, 'N/A');
                const expiresStr = formatEpochTimestamp(s.expires_at, 'N/A');

                item.innerHTML = `
                    <div class="account-details">
                        <div class="account-title-row">
                            <span class="account-username mono-num">${escapeHTML(s.ip_address || 'Unknown IP')}</span>
                            ${s.is_current ? '<span class="status-tag success">CURRENT</span>' : ''}
                        </div>
                        <div class="hint">${escapeHTML(s.user_agent || 'Unknown User-Agent')}</div>
                        <div class="memory-meta">
                            <span>Created: ${escapeHTML(createdStr)}</span>
                            <span>Expires: ${escapeHTML(expiresStr)}</span>
                        </div>
                    </div>
                    <div class="account-actions">
                        <button type="button" class="btn btn-danger btn-sm btn-revoke-session">
                            <i class="fa-solid fa-ban" aria-hidden="true"></i> Revoke
                        </button>
                    </div>
                `;

                const revokeBtn = item.querySelector('.btn-revoke-session');
                if (revokeBtn) {
                    revokeBtn.addEventListener('click', () => revokeSingleSession(s.session_id, s.is_current));
                }
                activeSessionsList.appendChild(item);
            });
        } catch (err) {
            activeSessionsList.innerHTML = `<div class="error-msg" style="display:block;">${escapeHTML(err.message)}</div>`;
        }
    }

    async function revokeSingleSession(sessionId, isCurrent) {
        const ok = await confirmAction({
            title: 'Revoke Login Session',
            message: isCurrent
                ? 'This is your current active session. Revoking it will sign you out immediately.'
                : 'Terminate this active login session?',
            confirmLabel: 'Revoke Session',
            danger: true
        });
        if (!ok) return;

        try {
            const res = await fetch(`/auth/sessions/${encodeURIComponent(sessionId)}`, { method: 'DELETE' });
            if (!res.ok) throw new Error(await extractErrorMessage(res, 'Failed to revoke session.'));
            if (isCurrent) {
                setStoredToken('');
                currentAccount = null;
                userRole = 'reader';
                isInitialized = false;
                PBWorkbench.notifyAccountChanged(null);
                window.history.pushState({ auth: true }, '', '/login');
                showLoginGate({ preserveAuthUrl: true });
                showToast('Current session revoked.', 'info');
            } else {
                showToast('Session revoked.', 'success');
                await loadActiveSessions();
            }
        } catch (err) {
            showToast(err.message, 'error');
        }
    }

    async function revokeOtherSessions() {
        const ok = await confirmAction({
            title: 'Revoke All Other Sessions',
            message: 'Sign out all other devices and browser sessions except this current session?',
            confirmLabel: 'Revoke Other Sessions',
            danger: true
        });
        if (!ok) return;

        try {
            const res = await fetch('/auth/sessions/revoke-others', { method: 'POST' });
            if (!res.ok) throw new Error(await extractErrorMessage(res, 'Failed to revoke other sessions.'));
            const data = await res.json();
            showToast(`Revoked ${data.revoked_count ?? 0} other session(s).`, 'success');
            await loadActiveSessions();
        } catch (err) {
            showToast(err.message, 'error');
        }
    }

    // Dead legacy section 21 (#authAdminTab) removed: IAM is unified under /app/pm/team and /app/admin/audit.

    // =========================================================================
    // 22. Pure Formatting & Parsing Helpers
    // =========================================================================
    function escapeHTML(val) {
        return toDisplayText(val, '').replace(/[&<>'"]/g, tag => ({
            '&': '&amp;',
            '<': '&lt;',
            '>': '&gt;',
            "'": '&#39;',
            '"': '&quot;'
    // Dead legacy #pluginsTab (Section 18) and #v3TestingTab (Section 19) handlers removed

        }[tag] || tag));
    }

    function safeParseJSON(val) {
        if (!val) return {};
        if (typeof val === 'object') return val;
        if (typeof val === 'string') {
            try {
                const parsed = JSON.parse(val);
                return (parsed && typeof parsed === 'object') ? parsed : {};
            } catch (_) {
                return {};
            }
        }
        return {};
    }

    function round(num, decimals) {
        if (num === null || num === undefined || Number.isNaN(Number(num))) return 0;
        return Number(Math.round(num + 'e' + decimals) + 'e-' + decimals);
    }

    function formatMarkdownLike(mdText) {
        return PBWorkbench.renderSafeMarkdown(mdText);
    }

    // Bind live SPA runtime into `PBWorkbench` bridge and initialize Persona Navigation
    PBWorkbench._bindAppRuntime({
        fetchImpl: window.fetch.bind(window),
        getContext: () => {
            const ctx = getProjectContext();
            return {
                projectId: ctx.baseProject,
                sourceId: ctx.sourceId,
                branch: ctx.branch,
                rawBranch: ctx.rawBranch,
                scopedId: ctx.scopedId,
                userId: currentAccount?.username || activeUser || 'default'
            };
        },
        getAccount: () => currentAccount,
        refreshAccount: refreshCurrentAccount,
        showToast,
        confirmAction,
        escapeHTML,
        registerRoutes: registerRoutesInternal,
        registerTabHooks: registerTabHooksInternal,
        navigateTo,
        onUnauthorized: () => {
            stopTopbarGatewayHealthPolling();
            stopKbBuildJobPolling({ clearJobs: true });
            kbBuildNotifiedTerminalJobs.clear();
            kbBuildJobsProjectId = '';
            lastGatewayHealthData = null;
            if (currentAccount) {
                setStoredToken('');
                currentAccount = null;
                userRole = 'reader';
                updateGesSeedTokenBanner(null);
                PBWorkbench.notifyAccountChanged(null);
                showLoginGate({ preserveAuthUrl: false });
            }
        }
    });
    PBWorkbench.rotateDefaultAdminToken = rotateDefaultAdminToken;

    window.PBApp = {
        ...(window.PBApp || {}),
        getActiveProjectMembershipRole: (projectId = '') => getActiveProjectMembershipRole(projectId),
        getActiveProjectId: () => getActiveProjectIdOrFallback(),
        isAdminAccount: () => userRole === 'admin',
        refreshTopbarGatewayHealth
    };

    window.PBGraphExplorer = {
        applyIncrementalPreview,
        finishLivePreviewAndReload,
        getNetwork: () => cgNetwork,
        getActiveProjectId: () => getActiveProjectIdOrFallback(),
        getActiveProjectMembershipRole: (projectId = '') => getActiveProjectMembershipRole(projectId)
    };

    initPersonaNav();
    syncPersonaNav(currentAccount);

    // Boot Auth Gate
    checkAuth();
}

if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', bootWorkbenchApp, { once: true });
} else {
    bootWorkbenchApp();
}
