/**
 * ProjectBrain GES — Admin Gateway Console (`admin_gateway_console.js`)
 *
 * Admin-only control plane for `/admin/gateway/*` (GES-30, spec §3.4):
 * 1. Upstreams panel: Mac Mini LM Studio upstream registry (masked keys only),
 *    create/edit/delete, Test Connection (`/test`), Sync Models (`/sync-models`),
 *    and live queue status badges (`/queue-status`).
 * 2. Model Aliases panel: `gateway_models` alias mapping CRUD.
 * 3. Project Policies panel: per-project model allow-list, quota ceilings,
 *    key TTL cap, DLP block flags and custom regex patterns.
 * 4. Global Gateway & ODC Security Settings panel (`/settings`): audit mode,
 *    retention/preview caps, DLP secret blocking, token TTLs, device flow and
 *    ODC Local-Only lock badges.
 *
 * Security posture:
 * - Calls ONLY `/admin/gateway/*` endpoints via `PBWorkbench.apiFetch`.
 * - Escapes EVERY dynamic value through `escapeHTML`.
 * - Zero inline event handlers: delegated listeners + `data-*` attributes.
 * - On HTTP 403 renders a data-free access-denied empty state.
 * - All DOM IDs are unique and prefixed with `ges-gw-`.
 */

import { PBWorkbench } from './workbench_bridge.js';
import { subscribeLocale } from './i18n.js';

const STYLE_ID = 'ges-gw-styles';
const TAB_HOOK_IDS = ['adminGatewayConsoleTab', 'adminGatewayTab'];
const PANEL_KEYS = ['upstreams', 'live', 'aliases', 'policies', 'roles', 'settings'];
const TAB_IDS = {
    upstreams: 'ges-gw-tab-upstreams',
    live: 'ges-gw-tab-live',
    aliases: 'ges-gw-tab-aliases',
    policies: 'ges-gw-tab-policies',
    roles: 'ges-gw-tab-roles',
    settings: 'ges-gw-tab-settings'
};
const PANEL_IDS = {
    upstreams: 'ges-gw-panel-upstreams',
    live: 'ges-gw-panel-live',
    aliases: 'ges-gw-panel-aliases',
    policies: 'ges-gw-panel-policies',
    roles: 'ges-gw-panel-roles',
    settings: 'ges-gw-panel-settings'
};
const PERM_GROUP_ORDER = [
    'Knowledge & Docs',
    'Download & Export',
    'PM/BA/QC',
    'Code & MCP',
    'LLM Gateway',
    'Team & IAM',
    'Audit & Security'
];
const PERM_GROUP_FALLBACK = {
    doc: 'Knowledge & Docs',
    req: 'Knowledge & Docs',
    rtm: 'Knowledge & Docs',
    kb: 'Knowledge & Docs',
    memory: 'Knowledge & Docs',
    onboarding: 'Knowledge & Docs',
    learning: 'Knowledge & Docs',
    portal: 'Knowledge & Docs',
    export: 'Download & Export',
    copilot: 'PM/BA/QC',
    release: 'PM/BA/QC',
    uat: 'PM/BA/QC',
    tracker: 'PM/BA/QC',
    qa: 'PM/BA/QC',
    adr: 'PM/BA/QC',
    contract: 'PM/BA/QC',
    code: 'Code & MCP',
    tool: 'Code & MCP',
    mcp: 'Code & MCP',
    llm: 'LLM Gateway',
    gateway: 'LLM Gateway',
    model: 'LLM Gateway',
    chat: 'LLM Gateway',
    iam: 'Team & IAM',
    team: 'Team & IAM',
    user: 'Team & IAM',
    audit: 'Audit & Security',
    dlp: 'Audit & Security',
    usage: 'Audit & Security',
    security: 'Audit & Security'
};
const BASE_ROLE_OPTIONS = ['admin', 'collaborator', 'reader'];
const SMART_CONTEXT_PROFILES = ['off', 'weak_local', 'balanced', 'custom'];
const SMART_CONTEXT_PROFILE_PRESETS = {
    off: 60000,
    weak_local: 12000,
    balanced: 24000,
    custom: null
};
const SMART_CONTEXT_MIN_TARGET_TOKENS = 4000;
const SMART_CONTEXT_MAX_TARGET_TOKENS = 60000;
const SMART_CONTEXT_DEFAULT_TARGET_TOKENS = 12000;
const SMART_CONTEXT_MIN_ENRICH_TOKENS = 250;
const SMART_CONTEXT_MAX_ENRICH_TOKENS = 2500;
const SMART_CONTEXT_DEFAULT_ENRICH_TOKENS = 1500;

let workbench = PBWorkbench;
let hostContainer = null;
let initialized = false;
let contextDirty = false;
let liveRefreshTimer = null;
const boundContainers = new WeakSet();

const GF_I18N = {
    en: {
        'gw.title': 'Admin Gateway Console',
        'gw.subtitle': 'Local LM Studio upstream registry, public model aliases, project policy ceilings and ODC air-gap controls.',
        'gw.denied.title': 'Access denied',
        'gw.denied.body': 'You do not have permission to view the Admin Gateway Console.',
        'gw.seedUnlock.title': 'Unlock ODC Administration',
        'gw.seedUnlock.body': 'This admin account is still using the Day-0 default seed token. ODC security mode locks AI Gateway and Roles & MCP until you rotate to a new secure token.',
        'gw.seedUnlock.detailLabel': 'Server detail:',
        'gw.seedUnlock.cta': 'Rotate Admin Token & Unlock Now',
        'gw.seedUnlock.busy': 'Rotating token...',
        'gw.tab.upstreams': 'AI Servers (Upstreams)',
        'gw.tab.live': 'Live Sessions & Queue',
        'gw.tab.aliases': 'Model Aliases',
        'gw.tab.policies': 'Project Policies',
        'gw.tab.roles': 'Roles & MCP',
        'gw.tab.settings': 'Gateway Settings',
        'gw.tabHint.upstreams': 'Register local Mac Mini LM Studio servers, test connectivity, sync models, and monitor live queues.',
        'gw.tabHint.live': 'Watch active and queued AI requests per member, anti-spam 429 counters, and cancel stuck streams.',
        'gw.tabHint.aliases': 'Map public alias names (e.g. ges-coder-fast) to upstream models so clients never see raw server IDs.',
        'gw.tabHint.policies': 'Configure allowed models, token/rate ceilings, key TTL caps, and DLP secret-blocking rules per project.',
        'gw.tabHint.roles': 'Manage the 10 system roles and custom roles, web capabilities, AI quotas, and CodeVista MCP tool access.',
        'gw.tabHint.settings': 'Review ODC local-only air-gap locks, Smart Context Filter for local LLMs, audit privacy mode, token lifetimes, and default anti-spam limits.',
        'roles.title': 'Role Catalog & MCP Management',
        'roles.subtitle': 'Manage the 10 system role defaults plus custom roles, web capabilities, AI quotas, CodeVista MCP tools, and per-user overrides.',
        'roles.create': '+ Create Custom Role',
        'roles.resetDefaults': 'Reset System Defaults',
        'roles.empty': 'No roles available.',
        'roles.system': 'System',
        'roles.custom': 'Custom',
        'roles.permissionCount': '{count} permission(s)',
        'roles.baseRole': 'Base role',
        'roles.llmEnabled': 'LLM enabled',
        'roles.llmDisabled': 'LLM disabled',
        'roles.quotas': 'Default LLM / Queue Quotas',
        'roles.edit': 'Edit',
        'roles.delete': 'Delete',
        'roles.modalCreateTitle': 'Create Custom Role',
        'roles.modalEditTitle': 'Edit Role',
        'roles.roleId': 'Role ID',
        'roles.roleIdHint': 'Immutable identifier, e.g. senior-dev',
        'roles.displayName': 'Display Name',
        'roles.description': 'Description',
        'roles.defaultRoute': 'Default Route',
        'roles.defaultRouteHint': 'Optional landing route, e.g. /app/overview',
        'roles.baseRoleSelect': 'Base Role',
        'roles.creatableByPm': 'Creatable by PM',
        'roles.llmEnabledLabel': 'LLM Enabled',
        'roles.permissionsHeading': 'Permissions',
        'roles.permissionsHint': 'Select the capabilities granted by this role.',
        'roles.rpm': 'Default RPM Limit',
        'roles.tpm': 'Default TPM Limit',
        'roles.daily': 'Daily Token Limit',
        'roles.concurrent': 'Max Concurrent / User',
        'roles.queued': 'Max Queued / User',
        'roles.minInterval': 'Min Interval (ms)',
        'roles.added': '+ added',
        'roles.removed': '- removed',
        'roles.adminOnly': 'Admin only',
        'roles.webPermHeading': 'Web & API Permissions',
        'roles.webPermHint': 'Select capabilities granted for web UI and REST API access.',
        'roles.mcpHeading': 'MCP Tools for CodeVista',
        'roles.mcpHint': 'Select the MCP tools this role may call from CodeVista clients. All (*) grants every catalog tool.',
        'roles.mcpBadgeAll': 'MCP: All (*)',
        'roles.mcpBadgeNone': 'MCP: Disabled',
        'roles.mcpBadgeCount': 'MCP: {count} tools',
        'roles.mcpToolCount': '{count} MCP tool(s)',
        'roles.mcpSelectAll': 'All *',
        'roles.mcpReadOnly': 'Read-only',
        'roles.mcpClear': 'Disable MCP',
        'roles.mcpAccessRead': 'Read',
        'roles.mcpAccessWrite': 'Write',
        'roles.mcpAccessAdmin': 'Admin',
        'roles.mcpCustomized': 'MCP Customized',
        'roles.mcpDefault': 'MCP Role Default',
        'roles.mcpAddedSummary': 'MCP Added',
        'roles.mcpRemovedSummary': 'MCP Removed',
        'roles.mcpEmpty': 'No MCP tools in catalog.',
        'roles.userPermResetMcp': 'Reset MCP to Role Default',
        'roles.msgUserMcpReset': 'User MCP tools reset to the role default.',
        'roles.userPermTitle': 'Customize User Permissions',
        'roles.userPermSubtitle': 'Pick or enter a username to inspect role defaults vs customized capabilities.',
        'roles.userPermLookup': 'Username',
        'roles.userPermLoad': 'Load Permissions',
        'roles.userPermLoadBtn': 'Load User',
        'roles.userPermNoUser': 'Enter a username to load per-user permissions.',
        'roles.userPermCustomized': 'Customized',
        'roles.userPermDefault': 'Role Default',
        'roles.userPermRole': 'Role preset',
        'roles.userPermSave': 'Save Custom Permissions',
        'roles.userPermReset': 'Reset to Role Default',
        'roles.userPermAddedSummary': 'Added',
        'roles.userPermRemovedSummary': 'Removed',
        'roles.saveRole': 'Save Role',
        'roles.deleteConfirmTitle': 'Delete custom role?',
        'roles.deleteConfirmMsg': 'Delete custom role {id}? Users assigned to this role may lose its permissions.',
        'roles.resetConfirmTitle': 'Reset system default roles?',
        'roles.resetConfirmMsg': 'Restore the 10 system init roles to their built-in default capabilities, MCP tools, and quotas?',
        'roles.resetConfirmBtn': 'Reset System Defaults',
        'roles.msgRoleSaved': 'Role saved successfully.',
        'roles.msgRoleDeleted': 'Role deleted successfully.',
        'roles.msgRoleReset': 'System default roles restored.',
        'roles.msgUserPermSaved': 'Custom user permissions saved.',
        'roles.msgUserPermReset': 'User permissions reset to the role default.',
        'common.refresh': 'Refresh',
        'common.loading': 'Loading...',
        'common.save': 'Save',
        'common.cancel': 'Cancel',
        'common.delete': 'Delete',
        'common.edit': 'Edit',
        'common.load': 'Load',
        'common.none': 'None',
        'common.yes': 'Yes',
        'common.no': 'No',
        'common.enabled': 'Enabled',
        'common.disabled': 'Disabled',
        'common.unknown': 'Unknown',
        'upstream.title': 'Registered Upstreams',
        'upstream.subtitle': 'Mac Mini LM Studio servers. API keys are masked and never returned in raw form.',
        'upstream.formAdd': 'Register Upstream',
        'upstream.formEdit': 'Edit Upstream',
        'upstream.id': 'Upstream ID',
        'upstream.idHint': 'Immutable identifier, e.g. macmini-m5',
        'upstream.displayName': 'Display Name',
        'upstream.baseUrl': 'Base URL',
        'upstream.apiKey': 'API Key',
        'upstream.apiKeyCreateHint': 'Optional; stored encrypted at rest.',
        'upstream.apiKeyEditHint': 'Leave blank to keep the existing key. Enter a value to rotate.',
        'upstream.providerType': 'Provider Type',
        'upstream.maxConcurrent': 'Max Concurrent Requests',
        'upstream.perUserConcurrent': 'Max Concurrent / User',
        'upstream.perUserQueue': 'Max Queued / User',
        'upstream.minInterval': 'Min Request Interval (ms)',
        'upstream.maxQueue': 'Max Queue Size',
        'upstream.queueTimeout': 'Queue Timeout (s)',
        'upstream.requestTimeout': 'Request Timeout (s)',
        'upstream.priority': 'Priority',
        'upstream.enabled': 'Enabled',
        'upstream.maskedKey': 'Masked API Key',
        'upstream.health': 'Health',
        'upstream.lastProbe': 'Last Probe',
        'upstream.test': 'Test Connection',
        'upstream.testing': 'Testing...',
        'upstream.sync': 'Sync Models',
        'upstream.syncing': 'Syncing...',
        'upstream.delete': 'Delete',
        'upstream.empty': 'No upstreams registered yet.',
        'upstream.deleteConfirmTitle': 'Delete upstream?',
        'upstream.deleteConfirmMsg': 'Delete upstream {id}? This cannot be undone.',
        'upstream.forceDeleteTitle': 'Upstream is referenced by models',
        'upstream.forceDeleteMsg': 'Upstream {id} is still referenced by model aliases. Force delete it anyway?',
        'upstream.forceDeleteBtn': 'Force Delete',
        'upstream.testOk': 'Connection probe succeeded.',
        'upstream.testFailed': 'Connection probe failed',
        'upstream.syncTitle': 'Discovered Models from Sync Models',
        'upstream.syncEmpty': 'Sync Models did not return any discovered models.',
        'upstream.useModel': 'Use as Alias',
        'upstream.syncDone': 'Model discovery complete. Raw IDs are never exposed until you create an alias.',
        'upstream.lastResult': 'Probe Result',
        'queue.title': 'Live Queue Status',
        'queue.refresh': 'Refresh Queue',
        'queue.empty': 'No queue snapshot available yet.',
        'queue.active': 'Active',
        'queue.queued': 'Queued',
        'queue.users': 'Users waiting',
        'queue.updated': 'Snapshot updated',
        'alias.title': 'Model Aliases',
        'alias.subtitle': 'Public alias IDs map to upstream model names. Clients only ever see the alias.',
        'alias.formAdd': 'Create Alias',
        'alias.formEdit': 'Edit Alias',
        'alias.aliasId': 'Alias ID',
        'alias.aliasIdHint': 'Public model ID, e.g. ges-coder-fast',
        'alias.displayName': 'Display Name',
        'alias.upstream': 'Upstream',
        'alias.upstreamModel': 'Upstream Model Name',
        'alias.modelType': 'Model Type',
        'alias.chat': 'Chat',
        'alias.embedding': 'Embedding',
        'alias.contextLength': 'Context Length',
        'alias.maxInput': 'Max Input Tokens',
        'alias.minRoleTier': 'Minimum Role Tier',
        'alias.supportsTools': 'Supports Tools',
        'alias.supportsVision': 'Supports Vision',
        'alias.enabled': 'Enabled',
        'alias.empty': 'No model aliases configured yet.',
        'alias.deleteConfirmTitle': 'Delete model alias?',
        'alias.deleteConfirmMsg': 'Delete alias {id}? Clients will no longer be able to call it.',
        'alias.pickUpstream': 'Select an upstream',
        'alias.rawModel': 'Upstream Model',
        'policy.title': 'Project Policies',
        'policy.subtitle': 'Per-project model allow-list, quota ceilings, key TTL caps and DLP secret controls.',
        'policy.project': 'Project',
        'policy.customProject': 'Load another project ID',
        'policy.loadProject': 'Load Project',
        'policy.missing': 'No stored policy exists yet for this project. Saving will create it with these values.',
        'policy.allowAll': 'Allow all enabled model aliases',
        'policy.allowedModels': 'Allowed Models (comma or newline separated)',
        'policy.allowedModelsHint': 'Available aliases',
        'policy.maxRpm': 'Max RPM Limit',
        'policy.maxTpm': 'Max TPM Limit',
        'policy.maxDaily': 'Max Daily Token Limit',
        'policy.projectDaily': 'Project Daily Token Limit',
        'policy.maxConcurrent': 'Max Concurrent Requests',
        'policy.perUserConcurrent': 'Max Concurrent / User',
        'policy.perUserQueue': 'Max Queued / User',
        'policy.minInterval': 'Min Request Interval (ms)',
        'policy.maxKeyTtl': 'Max Key TTL (days)',
        'policy.blockSecrets': 'DLP Block Secrets',
        'policy.blockDbPasswords': 'DLP Block DB Passwords',
        'policy.blockJwt': 'DLP Block JWT Tokens',
        'policy.customDlp': 'Custom DLP Patterns (JSON array)',
        'policy.customDlpHint': 'Example: [{"name":"employee_id","pattern":"EMP-\\\\d{6}","block":true}]',
        'policy.unlimitedHint': 'Leave quota ceilings blank for unlimited (subject to global defaults).',
        'settings.title': 'Global Gateway & ODC Security Settings',
        'settings.subtitle': 'Runtime gateway/ODC settings. Environment-pinned values stay locked and read-only.',
        'settings.odcTitle': 'ODC Local-Only Air-Gap Lock',
        'settings.odcLocked': 'ODC Local-Only Lock Active',
        'settings.odcUnlocked': 'Not Locked',
        'settings.odcLockedHelp': 'PB_ODC_LOCAL_ONLY is active. Cloud LLM providers, external connectors, public upstreams and self-registration are hard-blocked.',
        'settings.odcUnlockedHelp': 'The ODC Local-Only air-gap lock is not currently active.',
        'settings.auditMode': 'Audit Mode',
        'settings.metadataOnly': 'metadata_only (privacy-first, default)',
        'settings.maskedPreview': 'masked_preview (masked truncated preview)',
        'settings.auditPreviewChars': 'Audit Preview Chars (0-16384)',
        'settings.auditRetentionDays': 'Audit Retention Days (1-3650)',
        'settings.blockSecrets': 'Block Secrets (DLP hard-block)',
        'settings.allowDeviceFlow': 'Allow OAuth Device Flow',
        'settings.accessTtl': 'Access Token TTL (seconds)',
        'settings.refreshTtl': 'Refresh Token TTL (seconds)',
        'settings.defaultPerUserConcurrent': 'Default Max Concurrent / User',
        'settings.defaultPerUserQueue': 'Default Max Queued / User',
        'settings.defaultMinInterval': 'Default Min Request Interval (ms)',
        'settings.lockedBadge': 'Locked by .env',
        'settings.lockedByEnv': 'Locked by environment variable',
        'settings.allLocked': 'All editable settings are locked by environment variables.',
        'settings.scTitle': 'Smart Context Filter (Local LLM Optimization)',
        'settings.scSubtitle': 'Pure-CPU, zero-LLM pre-filter (strips ANSI/noise, deduplicates tool reads, prunes stale turns) running before the 60k safety-net compactor.',
        'settings.scStatsTitle': 'Token Savings Telemetry (Last {days} Days)',
        'settings.scViewByProjectUser': 'View by Project & User →',
        'settings.scKpiAvgSaved': 'Avg Token Saved',
        'settings.scKpiCacheHit': 'Prompt Cache Hit',
        'settings.scKpiCachedSub': '{tokens} cached',
        'settings.scKpiTokensSaved': 'Tokens Saved ({days}d)',
        'settings.scKpiDistilled': 'Requests Distilled',
        'settings.scKpiDeduped': 'Deduped Tool Reads',
        'settings.scKpiEnriched': 'KB Enriched Reqs',
        'settings.scKpiOfTotal': 'of {total} total',
        'settings.scProfile': 'Context Filter Profile',
        'settings.scProfileOff': 'Off (60k safety-net compaction only)',
        'settings.scProfileWeakLocal': 'Weak Local / Low-VRAM (~12k tokens — aggressive filter, speed-first)',
        'settings.scProfileBalanced': 'Balanced (~24k tokens — dedup + moderate pruning)',
        'settings.scProfileCustom': 'Custom token threshold (4,000 .. 60,000)',
        'settings.scTargetTokens': 'Target Input Tokens (4,000–60,000)',
        'settings.scTargetHintOff': 'Active filtering is off — only the 60,000-token safety-net compactor runs.',
        'settings.scTargetHintWeakLocal': 'Preset budget for Weak Local / Low-VRAM: ~12,000 input tokens.',
        'settings.scTargetHintBalanced': 'Preset budget for Balanced mode: ~24,000 input tokens.',
        'settings.scTargetHintCustom': 'Target prompt token ceiling for Stage 2 query-aware relevance pruning (4,000–60,000).',
        'settings.scAutoEnrich': 'Auto-inject Project-Brain KB Context (Auto-Enrich)',
        'settings.scAutoEnrichHint': 'Enforces document ACL and DLP secret masking (250ms timeout, fail-open; disabled for client/auditor).',
        'settings.scEnrichMaxTokens': 'KB Auto-Enrich Max Tokens (250–2,500)',
        'settings.scEnrichMaxHintOff': 'Enable Auto-Enrich to configure the KB snippet token cap.',
        'settings.scEnrichMaxHintOn': 'Maximum estimated tokens injected per request from Project-Brain KB (250–2,500).',
        'settings.scSave': 'Save Smart Context Filter',
        'settings.scSaved': 'Smart Context Filter settings saved.',
        'settings.scAllLocked': 'All Smart Context Filter settings are locked by .env.',
        'settings.scBadgeOff': 'Off · 60k safety net',
        'settings.scBadgeWeakLocal': 'Weak Local · ~12k',
        'settings.scBadgeBalanced': 'Balanced · ~24k',
        'settings.scBadgeCustom': 'Custom · {tokens}',
        'settings.readOnlyInfo': 'Effective Read-Only Configuration',
        'settings.publicBaseUrl': 'Public Base URL',
        'settings.publicGatewayUrl': 'Public Gateway URL',
        'settings.allowedHosts': 'Allowed Upstream Hosts',
        'settings.allowRegistration': 'Self-Registration',
        'settings.requireRestAuth': 'Require REST Auth',
        'msg.saved': 'Saved successfully.',
        'msg.deleted': 'Deleted successfully.',
        'msg.testing': 'Testing upstream connection...',
        'msg.syncing': 'Syncing models from upstream...',
        'msg.queueRefreshed': 'Queue status refreshed.',
        'msg.invalidNumber': '{field} must be a valid whole number.',
        'msg.numberRange': '{field} must be an integer between {min} and {max}.',
        'msg.invalidJson': '{field} must be valid JSON.',
        'msg.required': '{field} is required.',
        'msg.requestFailed': 'Request failed (HTTP {status}).',
        'msg.genericError': 'An unexpected error occurred.',
        'msg.settingsLocked': 'This setting is locked by an environment variable and cannot be changed.',
        'msg.invalidPatterns': 'Custom DLP patterns must be a JSON array of objects.',
        'live.title': 'Live Concurrent Sessions & Anti-Spam Queue',
        'live.subtitle': 'Active and queued gateway calls with per-user concurrency limits, queue depth and anti-spam 429 counters.',
        'live.autoRefresh': 'Auto-refresh',
        'live.off': 'Off',
        'live.refreshNow': 'Refresh Now',
        'live.updated': 'Updated',
        'live.activeCalls': 'Active Calls',
        'live.queuedCalls': 'Queued Calls',
        'live.activeUsers': 'Active Users',
        'live.spamBlocked': 'Spam Blocked 429',
        'live.perUserTitle': 'Per-User Concurrent Calls',
        'live.sessionsTitle': 'Live Individual Requests',
        'live.colUser': 'User',
        'live.colProjects': 'Projects',
        'live.colActiveLimit': 'Active / Limit',
        'live.colQueuedLimit': 'Queued / Limit',
        'live.colInFlight': 'In-flight',
        'live.colInterval': 'Min Interval (ms)',
        'live.colSpam': 'Spam Blocked 429',
        'live.colClientTypes': 'Client Types',
        'live.colActions': 'Actions',
        'live.colRequestId': 'Request ID',
        'live.colProject': 'Project',
        'live.colModel': 'Model',
        'live.colClientDevice': 'Client / Device',
        'live.colState': 'State',
        'live.colElapsedWait': 'Elapsed / Wait (ms)',
        'live.colStream': 'Stream',
        'live.killAll': 'Kill All',
        'live.cancel': 'Cancel',
        'live.noUsers': 'No active or queued users.',
        'live.noSessions': 'No live requests right now.',
        'live.elapsed': 'Elapsed',
        'live.wait': 'Wait',
        'live.cancelled': 'Live request cancelled.',
        'live.userCancelled': 'Cancelled {count} session(s) for {username}.'
    },
    vi: {
        'gw.title': 'Bảng điều khiển Admin Gateway',
        'gw.subtitle': 'Danh sách máy chủ LM Studio nội bộ, bí danh mô hình công khai, chính sách dự án và kiểm soát cách ly ODC.',
        'gw.denied.title': 'Truy cập bị từ chối',
        'gw.denied.body': 'Bạn không có quyền xem Bảng điều khiển Admin Gateway.',
        'gw.seedUnlock.title': 'Mở khóa Quản trị ODC',
        'gw.seedUnlock.body': 'Tài khoản Admin hiện vẫn đang dùng token mặc định khởi tạo (Day-0). Chế độ bảo mật ODC đang tạm khóa AI Gateway và 10 Vai trò & MCP cho đến khi bạn xoay sang token bảo mật mới.',
        'gw.seedUnlock.detailLabel': 'Chi tiết từ hệ thống:',
        'gw.seedUnlock.cta': 'Xoay Token Admin & Mở khóa ngay',
        'gw.seedUnlock.busy': 'Đang xoay token...',
        'gw.tab.upstreams': 'Máy chủ AI (Mac Mini)',
        'gw.tab.live': 'Phiên Live & Chống Spam',
        'gw.tab.aliases': 'Model & Alias',
        'gw.tab.policies': 'Chính sách Dự án',
        'gw.tab.roles': '10 Vai trò & MCP',
        'gw.tab.settings': 'Cài đặt Hệ thống',
        'gw.tabHint.upstreams': 'Khai báo máy chủ Mac Mini chạy LM Studio, kiểm tra kết nối, đồng bộ model và xem hàng đợi xử lý.',
        'gw.tabHint.live': 'Theo dõi các lượt gọi AI đang chạy theo từng thành viên, bộ đếm chặn spam 429 và hủy phiên bị treo.',
        'gw.tabHint.aliases': 'Đặt tên model dùng chung (VD: ges-coder-fast) trỏ về máy chủ nội bộ để ẩn ID gốc khỏi máy trạm.',
        'gw.tabHint.policies': 'Giới hạn danh sách model, hạn mức token/tốc độ, thời hạn khóa (TTL) và quy tắc chặn lộ bí mật (DLP) theo dự án.',
        'gw.tabHint.roles': 'Quản lý 10 vai trò hệ thống, vai trò tùy chỉnh, quyền web/API và bộ công cụ MCP cho CodeVista.',
        'gw.tabHint.settings': 'Xem khóa cách ly nội bộ ODC, Lọc Context Thông Minh cho LLM local, chế độ nhật ký kiểm toán, thời hạn đăng nhập và ngưỡng chống spam mặc định.',
        'roles.title': 'Quản lý 10 Vai trò & Công cụ MCP',
        'roles.subtitle': 'Quản lý 10 vai trò hệ thống mặc định (bao gồm Dev FE/BE), vai trò tùy chỉnh, quyền web, hạn mức AI và công cụ MCP cho CodeVista.',
        'roles.create': '+ Tạo vai trò tùy chỉnh',
        'roles.resetDefaults': 'Đặt lại mặc định hệ thống',
        'roles.empty': 'Chưa có vai trò nào.',
        'roles.system': 'Hệ thống',
        'roles.custom': 'Tùy chỉnh',
        'roles.permissionCount': '{count} quyền',
        'roles.baseRole': 'Vai trò gốc',
        'roles.llmEnabled': 'Bật LLM',
        'roles.llmDisabled': 'Tắt LLM',
        'roles.quotas': 'Hạn mức AI / Hàng đợi mặc định',
        'roles.edit': 'Sửa',
        'roles.delete': 'Xóa',
        'roles.modalCreateTitle': 'Tạo vai trò tùy chỉnh',
        'roles.modalEditTitle': 'Sửa vai trò',
        'roles.roleId': 'Mã vai trò',
        'roles.roleIdHint': 'Mã cố định, ví dụ senior-dev',
        'roles.displayName': 'Tên hiển thị',
        'roles.description': 'Mô tả',
        'roles.defaultRoute': 'Tuyến mặc định',
        'roles.defaultRouteHint': 'Tuyến đích tùy chọn, ví dụ /app/overview',
        'roles.baseRoleSelect': 'Vai trò gốc',
        'roles.creatableByPm': 'PM được phép tạo',
        'roles.llmEnabledLabel': 'Bật LLM',
        'roles.permissionsHeading': 'Quyền năng',
        'roles.permissionsHint': 'Chọn các quyền năng được cấp bởi vai trò này.',
        'roles.rpm': 'Giới hạn RPM mặc định',
        'roles.tpm': 'Giới hạn TPM mặc định',
        'roles.daily': 'Giới hạn token hàng ngày',
        'roles.concurrent': 'Đồng thời tối đa / người dùng',
        'roles.queued': 'Xếp hàng tối đa / người dùng',
        'roles.minInterval': 'Khoảng cách tối thiểu (ms)',
        'roles.added': '+ đã thêm',
        'roles.removed': '- đã gỡ',
        'roles.adminOnly': 'Chỉ Admin',
        'roles.webPermHeading': 'Quyền Web & API',
        'roles.webPermHint': 'Chọn quyền năng cho giao diện web và API REST.',
        'roles.mcpHeading': 'Công cụ MCP cho CodeVista',
        'roles.mcpHint': 'Chọn công cụ MCP mà vai trò này được gọi từ CodeVista. "Tất cả *" cấp toàn bộ danh mục.',
        'roles.mcpBadgeAll': 'MCP: Toàn quyền (*)',
        'roles.mcpBadgeNone': 'MCP: Đã tắt',
        'roles.mcpBadgeCount': 'MCP: {count} công cụ',
        'roles.mcpToolCount': '{count} công cụ MCP',
        'roles.mcpSelectAll': 'Tất cả *',
        'roles.mcpReadOnly': 'Chỉ đọc',
        'roles.mcpClear': 'Tắt MCP',
        'roles.mcpAccessRead': 'Đọc',
        'roles.mcpAccessWrite': 'Ghi',
        'roles.mcpAccessAdmin': 'Admin',
        'roles.mcpCustomized': 'MCP tùy chỉnh',
        'roles.mcpDefault': 'MCP mặc định vai trò',
        'roles.mcpAddedSummary': 'MCP đã thêm',
        'roles.mcpRemovedSummary': 'MCP đã gỡ',
        'roles.mcpEmpty': 'Chưa có công cụ MCP trong danh mục.',
        'roles.userPermResetMcp': 'Đặt lại MCP về mặc định vai trò',
        'roles.msgUserMcpReset': 'Đã đặt lại công cụ MCP của người dùng về mặc định vai trò.',
        'roles.userPermTitle': 'Tùy chỉnh quyền & MCP từng người dùng',
        'roles.userPermSubtitle': 'Nhập tên đăng nhập để so sánh quyền mặc định theo vai trò và chỉnh riêng quyền Web/MCP.',
        'roles.userPermLookup': 'Tên đăng nhập',
        'roles.userPermLoad': 'Tải quyền',
        'roles.userPermLoadBtn': 'Tải người dùng',
        'roles.userPermNoUser': 'Nhập tên đăng nhập để tải quyền riêng và công cụ MCP.',
        'roles.userPermCustomized': 'Đã tùy chỉnh',
        'roles.userPermDefault': 'Mặc định vai trò',
        'roles.userPermRole': 'Vai trò mẫu',
        'roles.userPermSave': 'Lưu quyền riêng',
        'roles.userPermReset': 'Đặt lại về mặc định vai trò',
        'roles.userPermAddedSummary': 'đã thêm',
        'roles.userPermRemovedSummary': 'đã gỡ',
        'roles.saveRole': 'Lưu vai trò',
        'roles.deleteConfirmTitle': 'Xóa vai trò tùy chỉnh?',
        'roles.deleteConfirmMsg': 'Xóa vai trò tùy chỉnh {id}? Người dùng được gán vai trò này có thể mất quyền.',
        'roles.resetConfirmTitle': 'Đặt lại vai trò hệ thống mặc định?',
        'roles.resetConfirmMsg': 'Khôi phục 10 vai trò hệ thống về quyền năng, công cụ MCP và hạn mức mặc định ban đầu?',
        'roles.resetConfirmBtn': 'Đặt lại mặc định hệ thống',
        'roles.msgRoleSaved': 'Đã lưu vai trò thành công.',
        'roles.msgRoleDeleted': 'Đã xóa vai trò thành công.',
        'roles.msgRoleReset': 'Đã khôi phục vai trò hệ thống mặc định.',
        'roles.msgUserPermSaved': 'Đã lưu quyền người dùng tùy chỉnh.',
        'roles.msgUserPermReset': 'Đã đặt lại quyền người dùng về mặc định vai trò.',
        'common.refresh': 'Làm mới',
        'common.loading': 'Đang tải...',
        'common.save': 'Lưu',
        'common.cancel': 'Hủy',
        'common.delete': 'Xóa',
        'common.edit': 'Sửa',
        'common.load': 'Tải',
        'common.none': 'Không có',
        'common.yes': 'Có',
        'common.no': 'Không',
        'common.enabled': 'Bật',
        'common.disabled': 'Tắt',
        'common.unknown': 'Không rõ',
        'upstream.title': 'Máy chủ nguồn đã đăng ký',
        'upstream.subtitle': 'Các máy chủ Mac Mini LM Studio. Khóa API được che và không bao giờ trả về dạng gốc.',
        'upstream.formAdd': 'Đăng ký máy chủ nguồn',
        'upstream.formEdit': 'Sửa máy chủ nguồn',
        'upstream.id': 'ID máy chủ nguồn',
        'upstream.idHint': 'Mã cố định, ví dụ macmini-m5',
        'upstream.displayName': 'Tên hiển thị',
        'upstream.baseUrl': 'URL cơ sở',
        'upstream.apiKey': 'Khóa API',
        'upstream.apiKeyCreateHint': 'Tùy chọn; được mã hóa khi lưu trữ.',
        'upstream.apiKeyEditHint': 'Để trống để giữ khóa hiện tại. Nhập giá trị mới để xoay khóa.',
        'upstream.providerType': 'Loại nhà cung cấp',
        'upstream.maxConcurrent': 'Số yêu cầu đồng thời tối đa',
        'upstream.perUserConcurrent': 'Đồng thời tối đa / người dùng',
        'upstream.perUserQueue': 'Xếp hàng tối đa / người dùng',
        'upstream.minInterval': 'Khoảng cách yêu cầu tối thiểu (ms)',
        'upstream.maxQueue': 'Kích thước hàng đợi tối đa',
        'upstream.queueTimeout': 'Hết giờ hàng đợi (giây)',
        'upstream.requestTimeout': 'Hết giờ yêu cầu (giây)',
        'upstream.priority': 'Độ ưu tiên',
        'upstream.enabled': 'Đang bật',
        'upstream.maskedKey': 'Khóa API đã che',
        'upstream.health': 'Tình trạng',
        'upstream.lastProbe': 'Lần kiểm tra gần nhất',
        'upstream.test': 'Kiểm tra kết nối',
        'upstream.testing': 'Đang kiểm tra...',
        'upstream.sync': 'Đồng bộ mô hình',
        'upstream.syncing': 'Đang đồng bộ...',
        'upstream.delete': 'Xóa',
        'upstream.empty': 'Chưa có máy chủ nguồn nào được đăng ký.',
        'upstream.deleteConfirmTitle': 'Xóa máy chủ nguồn?',
        'upstream.deleteConfirmMsg': 'Xóa máy chủ nguồn {id}? Không thể hoàn tác.',
        'upstream.forceDeleteTitle': 'Máy chủ nguồn đang được mô hình tham chiếu',
        'upstream.forceDeleteMsg': 'Máy chủ nguồn {id} vẫn được bí danh mô hình tham chiếu. Vẫn buộc xóa?',
        'upstream.forceDeleteBtn': 'Buộc xóa',
        'upstream.testOk': 'Kiểm tra kết nối thành công.',
        'upstream.testFailed': 'Kiểm tra kết nối thất bại',
        'upstream.syncTitle': 'Mô hình phát hiện từ Đồng bộ mô hình',
        'upstream.syncEmpty': 'Đồng bộ mô hình không trả về mô hình nào.',
        'upstream.useModel': 'Dùng làm bí danh',
        'upstream.syncDone': 'Đã phát hiện mô hình. ID gốc không được công khai cho đến khi bạn tạo bí danh.',
        'upstream.lastResult': 'Kết quả kiểm tra',
        'queue.title': 'Trạng thái hàng đợi trực tiếp',
        'queue.refresh': 'Làm mới hàng đợi',
        'queue.empty': 'Chưa có ảnh chụp hàng đợi.',
        'queue.active': 'Đang chạy',
        'queue.queued': 'Đang xếp hàng',
        'queue.users': 'Người dùng đang chờ',
        'queue.updated': 'Cập nhật lúc',
        'alias.title': 'Bí danh mô hình',
        'alias.subtitle': 'ID bí danh công khai ánh xạ tới tên mô hình nguồn. Ứng dụng khách chỉ thấy bí danh.',
        'alias.formAdd': 'Tạo bí danh',
        'alias.formEdit': 'Sửa bí danh',
        'alias.aliasId': 'ID bí danh',
        'alias.aliasIdHint': 'ID mô hình công khai, ví dụ ges-coder-fast',
        'alias.displayName': 'Tên hiển thị',
        'alias.upstream': 'Máy chủ nguồn',
        'alias.upstreamModel': 'Tên mô hình nguồn',
        'alias.modelType': 'Loại mô hình',
        'alias.chat': 'Trò chuyện',
        'alias.embedding': 'Nhúng',
        'alias.contextLength': 'Độ dài ngữ cảnh',
        'alias.maxInput': 'Token đầu vào tối đa',
        'alias.minRoleTier': 'Cấp vai trò tối thiểu',
        'alias.supportsTools': 'Hỗ trợ công cụ',
        'alias.supportsVision': 'Hỗ trợ thị giác',
        'alias.enabled': 'Đang bật',
        'alias.empty': 'Chưa cấu hình bí danh mô hình nào.',
        'alias.deleteConfirmTitle': 'Xóa bí danh mô hình?',
        'alias.deleteConfirmMsg': 'Xóa bí danh {id}? Ứng dụng khách sẽ không thể gọi mô hình này.',
        'alias.pickUpstream': 'Chọn máy chủ nguồn',
        'alias.rawModel': 'Mô hình nguồn',
        'policy.title': 'Chính sách dự án',
        'policy.subtitle': 'Danh sách mô hình cho phép, giới hạn hạn mức, TTL khóa và kiểm soát DLP theo từng dự án.',
        'policy.project': 'Dự án',
        'policy.customProject': 'Tải ID dự án khác',
        'policy.loadProject': 'Tải dự án',
        'policy.missing': 'Chưa có chính sách nào cho dự án này. Lưu sẽ tạo mới với các giá trị này.',
        'policy.allowAll': 'Cho phép tất cả bí danh mô hình đang bật',
        'policy.allowedModels': 'Mô hình được phép (phân tách bằng dấu phẩy hoặc xuống dòng)',
        'policy.allowedModelsHint': 'Bí danh khả dụng',
        'policy.maxRpm': 'Giới hạn RPM tối đa',
        'policy.maxTpm': 'Giới hạn TPM tối đa',
        'policy.maxDaily': 'Giới hạn token hàng ngày tối đa',
        'policy.projectDaily': 'Giới hạn token hàng ngày của dự án',
        'policy.maxConcurrent': 'Số yêu cầu đồng thời tối đa',
        'policy.perUserConcurrent': 'Đồng thời tối đa / người dùng',
        'policy.perUserQueue': 'Xếp hàng tối đa / người dùng',
        'policy.minInterval': 'Khoảng cách yêu cầu tối thiểu (ms)',
        'policy.maxKeyTtl': 'TTL khóa tối đa (ngày)',
        'policy.blockSecrets': 'DLP chặn bí mật',
        'policy.blockDbPasswords': 'DLP chặn mật khẩu DB',
        'policy.blockJwt': 'DLP chặn token JWT',
        'policy.customDlp': 'Mẫu DLP tùy chỉnh (mảng JSON)',
        'policy.customDlpHint': 'Ví dụ: [{"name":"employee_id","pattern":"EMP-\\\\d{6}","block":true}]',
        'policy.unlimitedHint': 'Để trống giới hạn hạn mức nếu không giới hạn (theo mặc định toàn cục).',
        'settings.title': 'Cài đặt Gateway & Bảo mật ODC toàn cục',
        'settings.subtitle': 'Cài đặt gateway/ODC lúc chạy. Giá trị ghim bởi biến môi trường sẽ bị khóa và chỉ đọc.',
        'settings.odcTitle': 'Khóa cách ly ODC Local-Only',
        'settings.odcLocked': 'Khóa ODC Local-Only đang bật',
        'settings.odcUnlocked': 'Chưa khóa',
        'settings.odcLockedHelp': 'PB_ODC_LOCAL_ONLY đang bật. Nhà cung cấp LLM đám mây, trình kết nối bên ngoài, máy chủ nguồn công cộng và tự đăng ký đều bị chặn cứng.',
        'settings.odcUnlockedHelp': 'Khóa cách ly ODC Local-Only hiện không bật.',
        'settings.auditMode': 'Chế độ kiểm toán',
        'settings.metadataOnly': 'metadata_only (ưu tiên riêng tư, mặc định)',
        'settings.maskedPreview': 'masked_preview (xem trước đã che, cắt ngắn)',
        'settings.auditPreviewChars': 'Ký tự xem trước kiểm toán (0-16384)',
        'settings.auditRetentionDays': 'Số ngày lưu kiểm toán (1-3650)',
        'settings.blockSecrets': 'Chặn bí mật (DLP chặn cứng)',
        'settings.allowDeviceFlow': 'Cho phép OAuth Device Flow',
        'settings.accessTtl': 'TTL token truy cập (giây)',
        'settings.refreshTtl': 'TTL token làm mới (giây)',
        'settings.defaultPerUserConcurrent': 'Đồng thời tối đa mặc định / người dùng',
        'settings.defaultPerUserQueue': 'Xếp hàng tối đa mặc định / người dùng',
        'settings.defaultMinInterval': 'Khoảng cách yêu cầu tối thiểu mặc định (ms)',
        'settings.lockedBadge': 'Khóa bởi .env',
        'settings.lockedByEnv': 'Bị khóa bởi biến môi trường (.env)',
        'settings.allLocked': 'Tất cả cài đặt có thể sửa đều bị khóa bởi biến môi trường.',
        'settings.scTitle': 'Lọc Context Thông Minh (Tối ưu LLM Local yếu)',
        'settings.scSubtitle': 'Bộ lọc CPU thuần 0-LLM (xóa ANSI/rác tiến trình, gộp kết quả tool trùng lặp, cắt hội thoại cũ theo truy vấn) chạy trước nén cứu hộ 60k.',
        'settings.scStatsTitle': 'Thống kê tiết kiệm Token ({days} ngày qua)',
        'settings.scViewByProjectUser': 'Xem theo Dự án & Từng người →',
        'settings.scKpiAvgSaved': 'Giảm trung bình',
        'settings.scKpiCacheHit': 'Cache Prompt Hit',
        'settings.scKpiCachedSub': '{tokens} từ cache',
        'settings.scKpiTokensSaved': 'Token tiết kiệm ({days}d)',
        'settings.scKpiDistilled': 'Lượt đã lọc',
        'settings.scKpiDeduped': 'Tool trùng đã gộp',
        'settings.scKpiEnriched': 'Lượt bơm KB',
        'settings.scKpiOfTotal': '/ {total} tổng lượt',
        'settings.scProfile': 'Chế độ lọc Context',
        'settings.scProfileOff': 'Tắt (chỉ nén cứu hộ 60k)',
        'settings.scProfileWeakLocal': 'Máy Local yếu / Low-VRAM (~12k tokens — lọc mạnh, ưu tiên tốc độ)',
        'settings.scProfileBalanced': 'Cân bằng (~24k tokens — dedup + lọc vừa phải)',
        'settings.scProfileCustom': 'Tùy chỉnh ngưỡng tokens (4,000 .. 60,000)',
        'settings.scTargetTokens': 'Ngưỡng Token đầu vào mục tiêu (4,000–60,000)',
        'settings.scTargetHintOff': 'Đang tắt lọc chủ động — chỉ kích hoạt bộ nén cứu hộ ở ngưỡng 60,000 tokens.',
        'settings.scTargetHintWeakLocal': 'Ngân sách mặc định cho Máy Local yếu / Low-VRAM: ~12,000 tokens đầu vào.',
        'settings.scTargetHintBalanced': 'Ngân sách mặc định cho chế độ Cân bằng: ~24,000 tokens đầu vào.',
        'settings.scTargetHintCustom': 'Trần token mục tiêu cho bước cắt lọc theo độ liên quan truy vấn (4,000–60,000).',
        'settings.scAutoEnrich': 'Tự động bơm ngữ cảnh Project-Brain KB (Auto-Enrich)',
        'settings.scAutoEnrichHint': 'Tuân thủ chặt ACL tài liệu + che bí mật DLP (timeout 250ms, tự bỏ qua khi lỗi; tắt cho client/auditor).',
        'settings.scEnrichMaxTokens': 'Giới hạn Token bơm KB tối đa (250–2,500)',
        'settings.scEnrichMaxHintOff': 'Bật Auto-Enrich để điều chỉnh giới hạn token bơm từ Project-Brain KB.',
        'settings.scEnrichMaxHintOn': 'Số token tối đa chèn thêm mỗi yêu cầu từ Project-Brain KB (250–2,500).',
        'settings.scSave': 'Lưu cấu hình Lọc Context',
        'settings.scSaved': 'Đã lưu cấu hình Lọc Context Thông Minh.',
        'settings.scAllLocked': 'Tất cả tùy chọn Lọc Context đang bị khóa bởi .env.',
        'settings.scBadgeOff': 'Tắt · cứu hộ 60k',
        'settings.scBadgeWeakLocal': 'Local yếu · ~12k',
        'settings.scBadgeBalanced': 'Cân bằng · ~24k',
        'settings.scBadgeCustom': 'Tùy chỉnh · {tokens}',
        'settings.readOnlyInfo': 'Cấu hình hiệu lực chỉ đọc',
        'settings.publicBaseUrl': 'URL cơ sở công khai',
        'settings.publicGatewayUrl': 'URL gateway công khai',
        'settings.allowedHosts': 'Máy chủ nguồn được phép',
        'settings.allowRegistration': 'Tự đăng ký',
        'settings.requireRestAuth': 'Bắt buộc xác thực REST',
        'msg.saved': 'Đã lưu thành công.',
        'msg.deleted': 'Đã xóa thành công.',
        'msg.testing': 'Đang kiểm tra kết nối máy chủ nguồn...',
        'msg.syncing': 'Đang đồng bộ mô hình từ máy chủ nguồn...',
        'msg.queueRefreshed': 'Đã làm mới trạng thái hàng đợi.',
        'msg.invalidNumber': '{field} phải là số nguyên hợp lệ.',
        'msg.numberRange': '{field} phải là số nguyên từ {min} đến {max}.',
        'msg.invalidJson': '{field} phải là JSON hợp lệ.',
        'msg.required': '{field} là bắt buộc.',
        'msg.requestFailed': 'Yêu cầu thất bại (HTTP {status}).',
        'msg.genericError': 'Đã xảy ra lỗi không mong muốn.',
        'msg.settingsLocked': 'Cài đặt này bị khóa bởi biến môi trường và không thể thay đổi.',
        'msg.invalidPatterns': 'Mẫu DLP tùy chỉnh phải là mảng JSON các đối tượng.',
        'live.title': 'Phiên đồng thời trực tiếp & Hàng đợi chống spam',
        'live.subtitle': 'Cuộc gọi gateway đang chạy và đang xếp hàng với giới hạn theo người dùng, độ sâu hàng đợi và bộ đếm 429 chống spam.',
        'live.autoRefresh': 'Tự động làm mới',
        'live.off': 'Tắt',
        'live.refreshNow': 'Làm mới ngay',
        'live.updated': 'Cập nhật lúc',
        'live.activeCalls': 'Cuộc gọi đang chạy',
        'live.queuedCalls': 'Cuộc gọi đang xếp hàng',
        'live.activeUsers': 'Người dùng hoạt động',
        'live.spamBlocked': 'Spam bị chặn 429',
        'live.perUserTitle': 'Cuộc gọi đồng thời theo người dùng',
        'live.sessionsTitle': 'Yêu cầu trực tiếp',
        'live.colUser': 'Người dùng',
        'live.colProjects': 'Dự án',
        'live.colActiveLimit': 'Đang chạy / Giới hạn',
        'live.colQueuedLimit': 'Đang xếp hàng / Giới hạn',
        'live.colInFlight': 'Đang xử lý',
        'live.colInterval': 'Khoảng cách tối thiểu (ms)',
        'live.colSpam': 'Spam bị chặn 429',
        'live.colClientTypes': 'Loại ứng dụng',
        'live.colActions': 'Thao tác',
        'live.colRequestId': 'Mã yêu cầu',
        'live.colProject': 'Dự án',
        'live.colModel': 'Mô hình',
        'live.colClientDevice': 'Ứng dụng / Thiết bị',
        'live.colState': 'Trạng thái',
        'live.colElapsedWait': 'Thời gian / Chờ (ms)',
        'live.colStream': 'Luồng',
        'live.killAll': 'Hủy tất cả',
        'live.cancel': 'Hủy',
        'live.noUsers': 'Không có người dùng đang chạy hoặc xếp hàng.',
        'live.noSessions': 'Hiện không có yêu cầu trực tiếp.',
        'live.elapsed': 'Thời gian',
        'live.wait': 'Chờ',
        'live.cancelled': 'Đã hủy yêu cầu trực tiếp.',
        'live.userCancelled': 'Đã hủy {count} phiên cho {username}.'
    }
};

function esc(value) {
    if (workbench && typeof workbench.escapeHTML === 'function') {
        return workbench.escapeHTML(value);
    }
    if (value === null || value === undefined) return '';
    return String(value).replace(/[&<>'"]/g, (tag) => ({
        '&': '&amp;',
        '<': '&lt;',
        '>': '&gt;',
        "'": '&#39;',
        '"': '&quot;'
    }[tag] || tag));
}

let lastEventLocale = '';

function getStoredLocaleSafe(key) {
    try {
        return typeof localStorage !== 'undefined' && localStorage ? (localStorage.getItem(key) || '') : '';
    } catch (_) {
        return '';
    }
}

function activeLocale() {
    const i18nLoc = (typeof window !== 'undefined' && window.PB_I18N && typeof window.PB_I18N.getLocale === 'function')
        ? window.PB_I18N.getLocale()
        : '';
    const raw = i18nLoc || getStoredLocaleSafe('pb_locale') || lastEventLocale || getStoredLocaleSafe('pb_ui_locale') || 'vi';
    return String(raw).trim().toLowerCase().startsWith('en') ? 'en' : 'vi';
}

function localizeBilingualLabel(label) {
    const text = String(label || '').trim();
    const parts = text.split(' / ');
    if (parts.length === 2) {
        return activeLocale() === 'vi' ? parts[1].trim() : parts[0].trim();
    }
    return text;
}

function tr(key, vars) {
    const locale = activeLocale();
    const dict = GF_I18N[locale] || GF_I18N.vi;
    let text = Object.prototype.hasOwnProperty.call(dict, key)
        ? dict[key]
        : (Object.prototype.hasOwnProperty.call(GF_I18N.en, key) ? GF_I18N.en[key] : key);
    if (vars && typeof vars === 'object') {
        text = String(text).replace(/\{([a-zA-Z0-9_]+)\}/g, (match, token) => (
            Object.prototype.hasOwnProperty.call(vars, token) && vars[token] !== undefined && vars[token] !== null
                ? String(vars[token])
                : match
        ));
    }
    return text;
}

function emptyUpstreamDraft() {
    return {
        upstream_id: '',
        display_name: '',
        base_url: '',
        api_key: '',
        provider_type: 'lmstudio',
        max_concurrent_requests: '2',
        max_concurrent_per_user: '2',
        max_queued_per_user: '5',
        min_request_interval_ms: '0',
        max_queue_size: '20',
        queue_timeout_seconds: '60',
        request_timeout_seconds: '180',
        priority: '100',
        is_enabled: true
    };
}

function emptyAliasDraft() {
    return {
        alias_id: '',
        display_name: '',
        upstream_id: '',
        upstream_model_name: '',
        model_type: 'chat',
        context_length: '',
        max_input_tokens: '',
        supports_tools: true,
        supports_vision: false,
        min_role_tier: 'trainee',
        is_enabled: true
    };
}

function emptyPolicyDraft() {
    return {
        allow_all_models: false,
        allowed_models: '',
        max_rpm_limit: '',
        max_tpm_limit: '',
        max_daily_token_limit: '',
        project_daily_token_limit: '',
        max_concurrent_requests: '2',
        max_concurrent_per_user: '',
        max_queued_per_user: '',
        min_request_interval_ms: '',
        max_key_ttl_days: '30',
        block_secrets: true,
        block_db_passwords: false,
        block_jwt_tokens: false,
        custom_dlp_patterns: '[]'
    };
}

function normalizeSmartContextProfile(raw) {
    const cleaned = String(raw || '').trim().toLowerCase();
    const mapped = cleaned === 'low_vram' ? 'weak_local' : cleaned;
    return SMART_CONTEXT_PROFILES.includes(mapped) ? mapped : 'off';
}

function emptySmartContextStats() {
    return {
        window_days: 7,
        total_requests: 0,
        distilled_requests: 0,
        tokens_before_total: 0,
        tokens_after_total: 0,
        tokens_saved_total: 0,
        avg_saved_pct: 0,
        deduped_tools_total: 0,
        enriched_requests: 0,
        prompt_tokens_total: 0,
        cached_tokens_total: 0,
        avg_cache_hit_pct: 0
    };
}

function normalizeSmartContextStats(raw) {
    const src = raw && typeof raw === 'object' ? raw : {};
    const toNonNegInt = (v, fallback = 0) => {
        const n = Number(v);
        return Number.isFinite(n) && n >= 0 ? Math.round(n) : fallback;
    };
    const toPct = (v) => {
        const n = Number(v);
        if (!Number.isFinite(n) || n < 0) return 0;
        return Math.min(100, Math.round(n * 10) / 10);
    };
    const windowDays = toNonNegInt(src.window_days, 7) || 7;
    const totalRequests = toNonNegInt(src.total_requests ?? src.requests_total, 0);
    const distilledRequests = toNonNegInt(src.distilled_requests ?? src.requests_distilled, 0);
    const tokensBefore = toNonNegInt(src.tokens_before_total ?? src.total_tokens_before, 0);
    const tokensAfter = toNonNegInt(src.tokens_after_total ?? src.total_tokens_after, 0);
    const tokensSaved = toNonNegInt(
        src.tokens_saved_total ?? src.total_tokens_saved,
        Math.max(0, tokensBefore - tokensAfter)
    );
    const avgSavedPct = toPct(
        src.avg_saved_pct !== undefined && src.avg_saved_pct !== null
            ? src.avg_saved_pct
            : (tokensBefore > 0 ? (tokensSaved / tokensBefore) * 100 : 0)
    );
    const dedupedTools = toNonNegInt(src.deduped_tools_total ?? src.deduped_tools_count, 0);
    const enrichedRequests = toNonNegInt(src.enriched_requests ?? src.enriched_count, 0);
    const promptTokensTotal = toNonNegInt(src.prompt_tokens_total, 0);
    const cachedTokensTotalRaw = toNonNegInt(src.cached_tokens_total, 0);
    const cachedTokensTotal = promptTokensTotal > 0
        ? Math.min(cachedTokensTotalRaw, promptTokensTotal)
        : cachedTokensTotalRaw;
    const avgCacheHitPct = toPct(
        src.avg_cache_hit_pct !== undefined && src.avg_cache_hit_pct !== null
            ? src.avg_cache_hit_pct
            : (promptTokensTotal > 0 ? (cachedTokensTotal / promptTokensTotal) * 100 : 0)
    );
    return {
        window_days: windowDays,
        total_requests: totalRequests,
        distilled_requests: distilledRequests,
        tokens_before_total: tokensBefore,
        tokens_after_total: tokensAfter,
        tokens_saved_total: tokensSaved,
        avg_saved_pct: avgSavedPct,
        deduped_tools_total: dedupedTools,
        enriched_requests: enrichedRequests,
        prompt_tokens_total: promptTokensTotal,
        cached_tokens_total: cachedTokensTotal,
        avg_cache_hit_pct: avgCacheHitPct
    };
}

function formatCompactCount(value) {
    const n = Number(value);
    if (!Number.isFinite(n)) return '0';
    const rounded = Math.round(n);
    if (Math.abs(rounded) >= 1000000) {
        return `${(rounded / 1000000).toFixed(2).replace(/\.?0+$/, '')}M`;
    }
    return rounded.toLocaleString('en-US');
}

function emptySettingsDraft() {
    return {
        audit_mode: 'metadata_only',
        audit_preview_chars: '2000',
        audit_retention_days: '30',
        block_secrets: true,
        allow_device_flow: true,
        access_token_ttl_seconds: '28800',
        refresh_token_ttl_seconds: '2592000',
        default_max_concurrent_per_user: '2',
        default_max_queued_per_user: '5',
        default_min_request_interval_ms: '0',
        smart_context_profile: 'off',
        smart_context_target_tokens: String(SMART_CONTEXT_DEFAULT_TARGET_TOKENS),
        smart_context_auto_enrich: false,
        smart_context_enrich_max_tokens: String(SMART_CONTEXT_DEFAULT_ENRICH_TOKENS)
    };
}

function emptyLiveSnapshot() {
    return {
        summary: {
            total_active: 0,
            total_queued: 0,
            total_in_flight: 0,
            active_users: 0,
            total_spam_rejected: 0
        },
        per_user: [],
        sessions: [],
        upstreams: []
    };
}

function emptyRoleDraft() {
    return {
        role_id: '',
        display_name: '',
        description: '',
        base_role: 'collaborator',
        creatable_by_pm: false,
        llm_enabled: true,
        default_route: '',
        capabilities: [],
        mcp_mode: 'all',
        mcp_tools: ['*'],
        default_rpm_limit: '',
        default_tpm_limit: '',
        default_daily_token_limit: '',
        default_max_concurrent: '',
        default_max_queued: '',
        default_min_interval_ms: ''
    };
}

function roleToDraft(role) {
    const r = role && typeof role === 'object' ? role : {};
    const val = (v) => (v === null || v === undefined ? '' : String(v));
    const mcpScope = roleMcpScopeFromRaw(r.effective_mcp_tools ?? r.mcp_tools, r.allowed_tools);
    return {
        role_id: asString(r.role_id),
        display_name: asString(r.display_name),
        description: asString(r.description),
        base_role: asString(r.base_role, 'collaborator') || 'collaborator',
        creatable_by_pm: toBool(r.creatable_by_pm, false),
        llm_enabled: toBool(r.llm_enabled, true),
        default_route: asString(r.default_route),
        capabilities: Array.isArray(r.capabilities) ? r.capabilities.map(c => String(c)) : [],
        mcp_mode: mcpScope.mode,
        mcp_tools: mcpScope.mode === 'all' ? ['*'] : (mcpScope.mode === 'none' ? [] : mcpScope.selected.slice()),
        default_rpm_limit: val(r.default_rpm_limit),
        default_tpm_limit: val(r.default_tpm_limit),
        default_daily_token_limit: val(r.default_daily_token_limit),
        default_max_concurrent: val(r.default_max_concurrent),
        default_max_queued: val(r.default_max_queued),
        default_min_interval_ms: val(r.default_min_interval_ms)
    };
}

function emptyUserPermState() {
    return {
        username: '',
        loading: false,
        loaded: false,
        saving: false,
        resetting: false,
        error: '',
        rolePreset: '',
        roleDefault: [],
        effective: [],
        selected: [],
        added: [],
        removed: [],
        customized: false,
        mcpDefault: [],
        mcpEffective: [],
        mcpDefaultMode: 'none',
        mcpDefaultSelected: [],
        mcpMode: 'none',
        mcpSelected: [],
        mcpAdded: [],
        mcpRemoved: [],
        mcpCustomized: false
    };
}

const state = {
    activePanel: 'upstreams',
    denied: false,
    deniedDetail: '',
    unlocking: false,
    loaded: false,
    loading: {
        all: false,
        upstreams: false,
        live: false,
        aliases: false,
        queue: false,
        policy: false,
        roles: false,
        settings: false
    },
    busy: {},
    errors: {
        upstreams: '',
        live: '',
        aliases: '',
        queue: '',
        policy: '',
        roles: '',
        settings: ''
    },
    formErrors: {
        upstream: '',
        alias: '',
        policy: '',
        roles: '',
        settings: '',
        smartContext: ''
    },
    contextProjectId: 'default',
    policyProject: 'default',
    policyProjects: [],
    customProjectInput: '',
    policyMissing: false,
    upstreams: [],
    models: [],
    queueStatus: [],
    queueLoadedAt: '',
    liveSessions: emptyLiveSnapshot(),
    liveLoadedAt: '',
    liveRefreshMs: 0,
    settings: null,
    smartContextStats: emptySmartContextStats(),
    lockSet: new Set(),
    policy: null,
    upstreamDraft: emptyUpstreamDraft(),
    editingUpstreamId: '',
    aliasDraft: emptyAliasDraft(),
    editingAliasId: '',
    policyDraft: emptyPolicyDraft(),
    settingsDraft: emptySettingsDraft(),
    testResults: {},
    syncResults: {},
    roles: [],
    permissionCatalog: [],
    mcpToolCatalog: [],
    mcpToolGroups: [],
    roleModal: null,
    userPerm: emptyUserPermState()
};

function toBool(value, fallback = false) {
    if (value === true || value === 1 || value === '1' || value === 'true') return true;
    if (value === false || value === 0 || value === '0' || value === 'false') return false;
    return fallback;
}

function asString(value, fallback = '') {
    if (value === null || value === undefined) return fallback;
    return String(value);
}

function asList(value) {
    if (Array.isArray(value)) return value;
    if (typeof value === 'string' && value.trim()) {
        return value.split(/[,\n]/).map(item => item.trim()).filter(Boolean);
    }
    return [];
}

function parseJsonArrayField(value) {
    if (Array.isArray(value)) return value;
    if (typeof value === 'string' && value.trim()) {
        try {
            const parsed = JSON.parse(value);
            return Array.isArray(parsed) ? parsed : [];
        } catch (_) {
            return [];
        }
    }
    return [];
}

function listText(value) {
    const items = Array.isArray(value) ? value : (() => {
        if (typeof value === 'string' && value.trim()) {
            try {
                const parsed = JSON.parse(value);
                if (Array.isArray(parsed)) return parsed;
            } catch (_) {
                return value.split(/[,\n]/).map(s => s.trim()).filter(Boolean);
            }
        }
        return [];
    })();
    return items.map(item => String(item)).filter(Boolean).join(', ');
}

function parseListText(raw) {
    const seen = new Set();
    const out = [];
    String(raw || '').split(/[,\n]/).forEach((part) => {
        const item = part.trim();
        if (item && !seen.has(item)) {
            seen.add(item);
            out.push(item);
        }
    });
    return out;
}

function nullableIntFromRaw(raw, label) {
    const text = String(raw === null || raw === undefined ? '' : raw).trim();
    if (!text) return null;
    if (!/^\d+$/.test(text)) {
        throw new Error(tr('msg.invalidNumber', { field: label }));
    }
    const num = Number(text);
    if (!Number.isSafeInteger(num) || num < 0) {
        throw new Error(tr('msg.invalidNumber', { field: label }));
    }
    return num;
}

function upstreamToDraft(upstream) {
    const u = upstream && typeof upstream === 'object' ? upstream : {};
    return {
        upstream_id: asString(u.upstream_id),
        display_name: asString(u.display_name),
        base_url: asString(u.base_url),
        api_key: '',
        provider_type: asString(u.provider_type, 'lmstudio') || 'lmstudio',
        max_concurrent_requests: asString(u.max_concurrent_requests, '2'),
        max_concurrent_per_user: asString(u.max_concurrent_per_user, '2'),
        max_queued_per_user: asString(u.max_queued_per_user, '5'),
        min_request_interval_ms: asString(u.min_request_interval_ms, '0'),
        max_queue_size: asString(u.max_queue_size, '20'),
        queue_timeout_seconds: asString(u.queue_timeout_seconds, '60'),
        request_timeout_seconds: asString(u.request_timeout_seconds, '180'),
        priority: asString(u.priority, '100'),
        is_enabled: toBool(u.is_enabled, true)
    };
}

function aliasToDraft(model) {
    const m = model && typeof model === 'object' ? model : {};
    return {
        alias_id: asString(m.alias_id),
        display_name: asString(m.display_name),
        upstream_id: asString(m.upstream_id),
        upstream_model_name: asString(m.upstream_model_name),
        model_type: asString(m.model_type, 'chat') || 'chat',
        context_length: m.context_length === null || m.context_length === undefined ? '' : asString(m.context_length),
        max_input_tokens: m.max_input_tokens === null || m.max_input_tokens === undefined ? '' : asString(m.max_input_tokens),
        supports_tools: toBool(m.supports_tools, true),
        supports_vision: toBool(m.supports_vision, false),
        min_role_tier: asString(m.min_role_tier, 'trainee') || 'trainee',
        is_enabled: toBool(m.is_enabled, true)
    };
}

function policyToDraft(policy) {
    const p = policy && typeof policy === 'object' ? policy : {};
    const allowedRaw = p.allowed_models !== undefined ? p.allowed_models : p.allowed_models_json;
    const customRaw = p.custom_dlp_patterns !== undefined ? p.custom_dlp_patterns : p.custom_dlp_patterns_json;
    const blockSecretsRaw = p.block_secrets !== undefined ? p.block_secrets : p.dlp_block_secrets;
    let customText = '[]';
    if (Array.isArray(customRaw)) {
        customText = JSON.stringify(customRaw, null, 2);
    } else if (typeof customRaw === 'string' && customRaw.trim()) {
        try {
            const parsed = JSON.parse(customRaw);
            customText = JSON.stringify(Array.isArray(parsed) ? parsed : [], null, 2);
        } catch (_) {
            customText = '[]';
        }
    }
    const valOrEmpty = (v) => (v === null || v === undefined ? '' : asString(v));
    return {
        allow_all_models: toBool(p.allow_all_models, false),
        allowed_models: listText(allowedRaw),
        max_rpm_limit: valOrEmpty(p.max_rpm_limit),
        max_tpm_limit: valOrEmpty(p.max_tpm_limit),
        max_daily_token_limit: valOrEmpty(p.max_daily_token_limit),
        project_daily_token_limit: valOrEmpty(p.project_daily_token_limit),
        max_concurrent_requests: valOrEmpty(p.max_concurrent_requests) || '2',
        max_concurrent_per_user: valOrEmpty(p.max_concurrent_per_user),
        max_queued_per_user: valOrEmpty(p.max_queued_per_user),
        min_request_interval_ms: valOrEmpty(p.min_request_interval_ms),
        max_key_ttl_days: valOrEmpty(p.max_key_ttl_days) || '30',
        block_secrets: toBool(blockSecretsRaw, true),
        block_db_passwords: toBool(p.block_db_passwords, false),
        block_jwt_tokens: toBool(p.block_jwt_tokens, false),
        custom_dlp_patterns: customText
    };
}

function settingsToDraft(settings) {
    const s = settings && typeof settings === 'object' ? settings : {};
    return {
        audit_mode: asString(s.audit_mode, 'metadata_only') === 'masked_preview' ? 'masked_preview' : 'metadata_only',
        audit_preview_chars: asString(s.audit_preview_chars, '2000'),
        audit_retention_days: asString(s.audit_retention_days, '30'),
        block_secrets: toBool(s.block_secrets, true),
        allow_device_flow: toBool(s.allow_device_flow, true),
        access_token_ttl_seconds: asString(s.access_token_ttl_seconds, '28800'),
        refresh_token_ttl_seconds: asString(s.refresh_token_ttl_seconds, '2592000'),
        default_max_concurrent_per_user: asString(s.default_max_concurrent_per_user, '2'),
        default_max_queued_per_user: asString(s.default_max_queued_per_user, '5'),
        default_min_request_interval_ms: asString(s.default_min_request_interval_ms, '0'),
        smart_context_profile: normalizeSmartContextProfile(s.smart_context_profile),
        smart_context_target_tokens: asString(s.smart_context_target_tokens, String(SMART_CONTEXT_DEFAULT_TARGET_TOKENS)),
        smart_context_auto_enrich: toBool(s.smart_context_auto_enrich, false),
        smart_context_enrich_max_tokens: asString(s.smart_context_enrich_max_tokens, String(SMART_CONTEXT_DEFAULT_ENRICH_TOKENS))
    };
}

function extractLockSet(data, settings) {
    const locks = new Set();
    const add = (key) => {
        if (key === null || key === undefined || key === '') return;
        let normalized = String(key).trim();
        normalized = normalized.replace(/^(gw|odc)\./, '');
        if (normalized === 'local_only') normalized = 'odc_local_only';
        if (normalized) locks.add(normalized);
    };
    const src = data && typeof data === 'object'
        ? (
            data.locked
            || data.locks
            || data.locked_fields
            || data.locked_settings
            || data.env_locks
            || (data.settings && (
                data.settings.locked
                || data.settings.locks
                || data.settings.locked_fields
                || data.settings.locked_settings
                || data.settings.env_locks
            ))
        )
        : null;
    if (Array.isArray(src)) {
        src.forEach(add);
    } else if (src && typeof src === 'object') {
        Object.entries(src).forEach(([key, value]) => {
            if (Array.isArray(value)) {
                value.forEach(add);
            } else if (value) {
                add(key);
            }
        });
    }
    if (settings && toBool(settings.local_only, false)) {
        locks.add('odc_local_only');
    }
    return locks;
}

function normalizeListPayload(data, keys) {
    if (Array.isArray(data)) return data;
    if (data && typeof data === 'object') {
        for (const key of keys) {
            if (Array.isArray(data[key])) return data[key];
        }
        if (Array.isArray(data.items)) return data.items;
        if (Array.isArray(data.data)) return data.data;
    }
    return [];
}

function normalizeQueuePayload(data) {
    let raw = normalizeListPayload(data, ['queue_status', 'queues', 'upstreams', 'items']);
    if (!raw.length && data && typeof data === 'object' && !Array.isArray(data)) {
        const mapped = [];
        Object.entries(data).forEach(([key, value]) => {
            if (value && typeof value === 'object' && !Array.isArray(value)) {
                mapped.push({ upstream_id: value.upstream_id || key, ...value });
            }
        });
        if (mapped.length) raw = mapped;
    }
    return raw
        .filter(item => item && typeof item === 'object')
        .map((item) => {
            const queuedRaw = item.queued_waiters;
            const usersRaw = item.users_waiting;
            const queued = Array.isArray(queuedRaw) ? queuedRaw.length : (Number(queuedRaw) || 0);
            const users = Array.isArray(usersRaw) ? usersRaw.length : (Number(usersRaw) || 0);
            return {
                upstream_id: asString(item.upstream_id || item.id || item.upstream || ''),
                active_slots: Number(item.active_slots ?? item.active ?? 0) || 0,
                max_concurrent_requests: Number(item.max_concurrent_requests ?? item.max_slots ?? 0) || 0,
                queued_waiters: queued,
                max_queue_size: Number(item.max_queue_size ?? item.max_queue ?? 0) || 0,
                users_waiting: users
            };
        });
}

function normalizeLiveSessionsPayload(data) {
    const src = data && typeof data === 'object' ? data : {};
    const summaryRaw = src.summary && typeof src.summary === 'object' ? src.summary : {};
    const toNum = (value) => {
        const n = Number(value);
        return Number.isFinite(n) ? n : 0;
    };
    const toNullableNum = (value) => {
        if (value === null || value === undefined || value === '') return null;
        const n = Number(value);
        return Number.isFinite(n) ? n : null;
    };
    const perUserRaw = normalizeListPayload(src, ['per_user', 'users']);
    const sessionsRaw = normalizeListPayload(src, ['sessions', 'calls', 'requests']);
    const upstreamsRaw = normalizeListPayload(src, ['upstreams', 'queues']);
    const totalActive = toNum(summaryRaw.total_active);
    const totalQueued = toNum(summaryRaw.total_queued);
    return {
        summary: {
            total_active: totalActive,
            total_queued: totalQueued,
            total_in_flight: summaryRaw.total_in_flight === undefined || summaryRaw.total_in_flight === null
                ? totalActive + totalQueued
                : toNum(summaryRaw.total_in_flight),
            active_users: toNum(summaryRaw.active_users),
            total_spam_rejected: toNum(summaryRaw.total_spam_rejected)
        },
        per_user: perUserRaw.filter(item => item && typeof item === 'object').map((item) => {
            const activeCount = toNum(item.active_count);
            const queuedCount = toNum(item.queued_count);
            return {
                username: asString(item.username),
                role: asString(item.role),
                project_ids: asList(item.project_ids),
                active_count: activeCount,
                queued_count: queuedCount,
                total_in_flight: item.total_in_flight === undefined || item.total_in_flight === null
                    ? activeCount + queuedCount
                    : toNum(item.total_in_flight),
                max_concurrent_limit: toNullableNum(item.max_concurrent_limit),
                max_queued_limit: toNullableNum(item.max_queued_limit),
                min_interval_ms: toNullableNum(item.min_interval_ms),
                spam_rejected_count: toNum(item.spam_rejected_count),
                client_types: asList(item.client_types)
            };
        }),
        sessions: sessionsRaw.filter(item => item && typeof item === 'object').map(item => ({
            request_id: asString(item.request_id),
            username: asString(item.username),
            role: asString(item.role),
            project_id: asString(item.project_id),
            client_type: asString(item.client_type),
            device_id: asString(item.device_id),
            key_alias: asString(item.key_alias),
            model_alias: asString(item.model_alias),
            upstream_id: asString(item.upstream_id),
            state: asString(item.state, 'queued') || 'queued',
            stream: toBool(item.stream, false),
            client_ip: asString(item.client_ip),
            queued_at: item.queued_at ?? null,
            started_at: item.started_at ?? null,
            elapsed_ms: toNullableNum(item.elapsed_ms),
            queue_wait_ms: toNullableNum(item.queue_wait_ms)
        })),
        upstreams: upstreamsRaw.filter(item => item && typeof item === 'object')
    };
}

function formatMs(value) {
    if (value === null || value === undefined || value === '') return '—';
    const n = Number(value);
    return Number.isFinite(n) ? `${Math.round(n)} ms` : String(value);
}

function limitValueText(value) {
    if (value === null || value === undefined || value === '') return '—';
    const n = Number(value);
    return Number.isFinite(n) ? String(n) : String(value);
}

function liveStateBadgeHtml(rawState) {
    const stateText = String(rawState || 'unknown').trim().toUpperCase() || 'UNKNOWN';
    if (stateText === 'RUNNING') {
        return `<span class="ges-live-state ges-live-state-running"><span class="ges-live-pulse-dot" aria-hidden="true"></span>${esc(stateText)}</span>`;
    }
    if (stateText === 'QUEUED') {
        return `<span class="ges-live-state ges-live-state-queued"><i class="fa-solid fa-hourglass-half" aria-hidden="true"></i> ${esc(stateText)}</span>`;
    }
    return `<span class="ges-live-state">${esc(stateText)}</span>`;
}

function spamCountPillHtml(count) {
    const n = Number(count);
    const safe = Number.isFinite(n) ? n : 0;
    return `<span class="ges-live-spam-pill${safe === 0 ? ' is-zero' : ''}">${esc(String(safe))}</span>`;
}

function normalizeSyncPayload(data) {
    const source = data && typeof data === 'object' ? data : {};
    const rawList = source.discovered_models
        ?? source.models
        ?? source.raw_model_ids
        ?? source.data
        ?? source.discovered
        ?? [];
    let list = Array.isArray(rawList) ? rawList : [];
    if (!list.length && Array.isArray(source.items)) list = source.items;
    const suggestedRaw = source.suggested_aliases ?? source.suggestions ?? source.aliases ?? [];
    const suggestedList = Array.isArray(suggestedRaw) ? suggestedRaw : [];
    const items = list.map((item, index) => {
        if (typeof item === 'string') {
            const suggestion = suggestedList[index];
            const suggested = typeof suggestion === 'string'
                ? suggestion
                : asString(suggestion && (suggestion.alias_id || suggestion.alias || suggestion.suggested_alias || suggestion.suggested));
            return { modelId: item, suggestedAlias: suggested };
        }
        if (item && typeof item === 'object') {
            const modelId = asString(
                item.id ?? item.model_id ?? item.upstream_model_name ?? item.raw_model_id ?? item.name
            );
            const suggested = asString(
                item.suggested_alias ?? item.alias_id ?? item.alias ?? item.suggested ?? ''
            );
            return { modelId, suggestedAlias: suggested };
        }
        return { modelId: '', suggestedAlias: '' };
    }).filter(item => item.modelId);
    return {
        discovered: items,
        message: asString(source.message || source.detail || '')
    };
}

function formatTs(ts) {
    if (ts === null || ts === undefined || ts === '' || ts === 0 || ts === '0') return '—';
    const num = Number(ts);
    const date = Number.isFinite(num) && num > 0
        ? new Date(num > 1e11 ? num : num * 1000)
        : new Date(ts);
    return Number.isNaN(date.getTime()) ? String(ts) : date.toLocaleString();
}

function injectStyles() {
    if (typeof document === 'undefined' || document.getElementById(STYLE_ID)) return;
    const style = document.createElement('style');
    style.id = STYLE_ID;
    style.textContent = `
        .ges-gw-shell { display: flex; flex-direction: column; gap: 1rem; }
        .ges-gw-header { display: flex; align-items: flex-start; justify-content: space-between; gap: 1rem; flex-wrap: wrap; }
        .ges-gw-title { margin: 0; font-size: 1.25rem; font-weight: 800; color: var(--text-primary); }
        .ges-gw-subtitle { margin: 0.25rem 0 0; font-size: 0.84rem; color: var(--text-muted); max-width: 780px; }
        .ges-gw-header-actions { display: flex; align-items: center; gap: 0.5rem; flex-wrap: wrap; }
        .ges-gw-tabs { display: flex; align-items: center; gap: 0.4rem; flex-wrap: wrap; border-bottom: 1px solid var(--border-subtle); padding-bottom: 0.55rem; }
        .ges-gw-tab-btn {
            display: inline-flex; align-items: center; gap: 0.45rem;
            padding: 0.48rem 0.85rem; border-radius: var(--radius-sm);
            border: 1px solid var(--border-subtle); background: var(--bg-surface);
            color: var(--text-muted); font-size: 0.83rem; font-weight: 600; cursor: pointer;
            transition: all var(--transition);
        }
        .ges-gw-tab-btn:hover { color: var(--text-primary); border-color: var(--border-strong); background: var(--bg-elevated); }
        .ges-gw-tab-btn.is-active { background: var(--brand-tint); color: var(--brand); border-color: color-mix(in oklab, var(--brand) 45%, transparent); }
        .ges-gw-count {
            display: inline-flex; align-items: center; justify-content: center;
            min-width: 1.25rem; height: 1.25rem; padding: 0 0.35rem; border-radius: 999px;
            font-size: 0.7rem; font-weight: 700; font-family: var(--font-mono);
            background: var(--bg-elevated); color: var(--text-primary);
        }
        .ges-gw-panel-hint { margin: -0.35rem 0 0; font-size: 0.81rem; color: var(--text-muted); line-height: 1.45; }
        .ges-gw-panel { display: none; flex-direction: column; gap: 1rem; }
        .ges-gw-panel.is-active { display: flex; }
        .ges-gw-card {
            display: flex; flex-direction: column; gap: 0.75rem;
            padding: 0.95rem 1.05rem; border-radius: var(--radius-md);
            border: 1px solid var(--border-subtle); background: var(--bg-surface);
        }
        .ges-gw-card-head { display: flex; align-items: center; justify-content: space-between; gap: 0.75rem; flex-wrap: wrap; }
        .ges-gw-card h3 { margin: 0; font-size: 0.95rem; font-weight: 700; color: var(--text-primary); }
        .ges-gw-card h4 { margin: 0; font-size: 0.85rem; font-weight: 700; color: var(--text-primary); }
        .ges-gw-form-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr)); gap: 0.7rem; }
        .ges-gw-field { display: flex; flex-direction: column; gap: 0.25rem; min-width: 0; }
        .ges-gw-field label { font-size: 0.74rem; font-weight: 600; color: var(--text-muted); }
        .ges-gw-field-full { grid-column: 1 / -1; }
        .ges-gw-input, .ges-gw-select, .ges-gw-textarea {
            padding: 0.45rem 0.65rem; border-radius: var(--radius-sm);
            border: 1px solid var(--border-subtle); background: var(--bg-canvas);
            color: var(--text-primary); font-size: 0.84rem; font-family: var(--font-sans);
            width: 100%; box-sizing: border-box;
        }
        .ges-gw-textarea { resize: vertical; min-height: 78px; font-family: var(--font-mono); font-size: 0.78rem; }
        .ges-gw-input:focus, .ges-gw-select:focus, .ges-gw-textarea:focus { outline: 2px solid color-mix(in oklab, var(--brand) 35%, transparent); border-color: var(--brand); }
        .ges-gw-input:disabled, .ges-gw-select:disabled, .ges-gw-textarea:disabled { opacity: 0.65; cursor: not-allowed; }
        .ges-gw-check { display: inline-flex; align-items: center; gap: 0.45rem; font-size: 0.83rem; color: var(--text-primary); padding-top: 1.15rem; }
        .ges-gw-hint { font-size: 0.73rem; color: var(--text-muted); line-height: 1.4; }
        .ges-gw-btn {
            display: inline-flex; align-items: center; gap: 0.4rem;
            padding: 0.45rem 0.8rem; border-radius: var(--radius-sm);
            border: 1px solid var(--border-subtle); background: var(--bg-elevated);
            color: var(--text-primary); font-size: 0.82rem; font-weight: 600; cursor: pointer;
            transition: all var(--transition);
        }
        .ges-gw-btn:hover:not(:disabled) { border-color: var(--border-strong); background: var(--brand-tint); color: var(--brand); }
        .ges-gw-btn:disabled { opacity: 0.55; cursor: not-allowed; }
        .ges-gw-btn-primary { background: var(--brand); color: var(--brand-on); border-color: var(--brand); }
        .ges-gw-btn-primary:hover:not(:disabled) { background: var(--brand); color: var(--brand-on); filter: brightness(1.05); }
        .ges-gw-btn-danger { color: var(--danger); border-color: color-mix(in oklab, var(--danger) 35%, transparent); background: var(--danger-tint); }
        .ges-gw-btn-danger:hover:not(:disabled) { color: var(--danger); background: var(--danger-tint); }
        .ges-gw-btn-sm { padding: 0.3rem 0.55rem; font-size: 0.75rem; }
        .ges-gw-actions { display: flex; align-items: center; gap: 0.4rem; flex-wrap: wrap; }
        .ges-gw-form-actions { display: flex; align-items: center; gap: 0.5rem; flex-wrap: wrap; }
        .ges-gw-item-list { display: flex; flex-direction: column; gap: 0.65rem; }
        .ges-gw-item {
            display: flex; flex-direction: column; gap: 0.5rem;
            padding: 0.75rem 0.85rem; border-radius: var(--radius-sm);
            border: 1px solid var(--border-subtle); background: var(--bg-canvas);
        }
        .ges-gw-item-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 0.75rem; flex-wrap: wrap; }
        .ges-gw-item-title { font-size: 0.9rem; font-weight: 700; color: var(--text-primary); word-break: break-word; }
        .ges-gw-item-meta { display: flex; flex-wrap: wrap; gap: 0.4rem 0.9rem; font-size: 0.77rem; color: var(--text-muted); }
        .ges-gw-item-meta b { color: var(--text-primary); font-weight: 600; word-break: break-word; }
        .ges-gw-badge {
            display: inline-flex; align-items: center; gap: 0.3rem;
            padding: 0.16rem 0.55rem; border-radius: 999px; font-size: 0.72rem; font-weight: 700;
            border: 1px solid var(--border-subtle); background: var(--bg-elevated); color: var(--text-primary);
        }
        .ges-gw-badge-ok { background: var(--success-tint); color: var(--success); border-color: color-mix(in oklab, var(--success) 38%, transparent); }
        .ges-gw-badge-warn { background: var(--amber-tint); color: var(--amber); border-color: color-mix(in oklab, var(--amber) 38%, transparent); }
        .ges-gw-badge-danger { background: var(--danger-tint); color: var(--danger); border-color: color-mix(in oklab, var(--danger) 38%, transparent); }
        .ges-gw-badge-info { background: var(--info-tint); color: var(--info); border-color: color-mix(in oklab, var(--info) 38%, transparent); }
        .ges-gw-lock-badge {
            display: inline-flex; align-items: center; gap: 0.3rem;
            padding: 0.16rem 0.5rem; border-radius: 999px; font-size: 0.7rem; font-weight: 700;
            background: var(--amber-tint); color: var(--amber);
            border: 1px solid color-mix(in oklab, var(--amber) 38%, transparent);
            margin-left: 0.35rem;
        }
        .ges-gw-alert { padding: 0.65rem 0.85rem; border-radius: var(--radius-sm); font-size: 0.82rem; }
        .ges-gw-alert-err { background: var(--danger-tint); color: var(--danger); border: 1px solid color-mix(in oklab, var(--danger) 35%, transparent); }
        .ges-gw-alert-info { background: var(--info-tint); color: var(--text-primary); border: 1px solid color-mix(in oklab, var(--info) 35%, transparent); }
        .ges-gw-alert-warn { background: var(--amber-tint); color: var(--text-primary); border: 1px solid color-mix(in oklab, var(--amber) 35%, transparent); }
        .ges-gw-empty { padding: 0.85rem; border-radius: var(--radius-sm); border: 1px dashed var(--border-subtle); color: var(--text-muted); font-size: 0.83rem; text-align: center; }
        .ges-gw-loading { font-size: 0.82rem; color: var(--text-muted); padding: 0.45rem 0; }
        .ges-gw-queue-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 0.65rem; }
        .ges-gw-queue-card { padding: 0.65rem 0.75rem; border-radius: var(--radius-sm); border: 1px solid var(--border-subtle); background: var(--bg-canvas); display: flex; flex-direction: column; gap: 0.35rem; }
        .ges-gw-sync-list { display: flex; flex-direction: column; gap: 0.4rem; }
        .ges-gw-sync-row { display: flex; align-items: center; justify-content: space-between; gap: 0.65rem; flex-wrap: wrap; padding: 0.45rem 0.55rem; border-radius: var(--radius-sm); border: 1px solid var(--border-subtle); background: var(--bg-surface); font-size: 0.8rem; }
        .ges-gw-table-wrap { overflow-x: auto; border: 1px solid var(--border-subtle); border-radius: var(--radius-sm); background: var(--bg-surface); }
        .ges-gw-table { width: 100%; border-collapse: collapse; font-size: 0.81rem; }
        .ges-gw-table th, .ges-gw-table td { padding: 0.5rem 0.6rem; text-align: left; border-bottom: 1px solid var(--border-subtle); vertical-align: top; }
        .ges-gw-table th { font-size: 0.7rem; text-transform: uppercase; letter-spacing: 0.04em; color: var(--text-muted); background: var(--bg-elevated); white-space: nowrap; }
        .ges-gw-table tbody tr:last-child td { border-bottom: none; }
        .ges-gw-mono { font-family: var(--font-mono); font-size: 0.76rem; word-break: break-word; }
        .ges-gw-odc-card { border-color: color-mix(in oklab, var(--amber) 45%, var(--border-subtle)); background: var(--amber-tint); }
        .ges-gw-odc-row { display: flex; align-items: center; justify-content: space-between; gap: 0.75rem; flex-wrap: wrap; }
        .ges-gw-kv-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 0.55rem; }
        .ges-gw-kv { padding: 0.5rem 0.6rem; border-radius: var(--radius-sm); border: 1px solid var(--border-subtle); background: var(--bg-canvas); display: flex; flex-direction: column; gap: 0.2rem; font-size: 0.78rem; }
        .ges-gw-kv span:first-child { color: var(--text-muted); font-size: 0.71rem; font-weight: 600; }
        .ges-gw-kv b { color: var(--text-primary); word-break: break-word; font-weight: 600; }
        .ges-gw-denied { padding: 2rem 1rem; align-items: center; justify-content: center; }
        .ges-gw-denied-card {
            max-width: 460px; text-align: center; padding: 1.5rem 1.35rem;
            border-radius: var(--radius-md); border: 1px solid var(--border-subtle);
            background: var(--bg-surface); display: flex; flex-direction: column; align-items: center; gap: 0.55rem;
        }
        .ges-gw-denied-card i { font-size: 1.6rem; color: var(--danger); }
        .ges-gw-denied-card h2 { margin: 0; font-size: 1.05rem; color: var(--text-primary); }
        .ges-gw-denied-card p { margin: 0; font-size: 0.84rem; color: var(--text-muted); }
        .ges-gw-unlock-card {
            max-width: 560px;
            border-color: color-mix(in oklab, var(--amber) 55%, var(--border-subtle));
            background: color-mix(in oklab, var(--amber-tint) 65%, var(--bg-surface));
            gap: 0.7rem;
        }
        .ges-gw-unlock-card > i { color: var(--amber); font-size: 1.85rem; }
        .ges-gw-denied-detail {
            width: 100%;
            font-family: var(--font-mono);
            font-size: 0.74rem;
            line-height: 1.4;
            padding: 0.45rem 0.65rem;
            border-radius: var(--radius-sm);
            border: 1px solid var(--border-subtle);
            background: var(--bg-canvas);
            color: var(--text-muted);
            word-break: break-word;
            text-align: left;
        }
        .ges-gw-unlock-actions { margin-top: 0.25rem; display: flex; justify-content: center; }
        .ges-gw-modal-overlay {
            position: fixed; inset: 0; z-index: 2000; display: flex; align-items: center; justify-content: center;
            padding: 20px; background: rgba(15, 23, 42, 0.58); backdrop-filter: blur(2px);
            overflow-y: auto; overscroll-behavior: contain;
        }
        .ges-gw-modal {
            width: min(920px, calc(100vw - 40px)); max-height: calc(100dvh - 40px); overflow-y: auto;
            border: 1px solid var(--ges-border-strong, var(--border-strong)); border-radius: 12px;
            background: var(--ges-surface, var(--bg-surface)); color: var(--ges-text, var(--text-primary));
            box-shadow: var(--ges-shadow-popover, var(--shadow-overlay));
            padding: 1.1rem 1.25rem; display: flex; flex-direction: column; gap: 0.85rem;
            overscroll-behavior: contain;
        }
        .ges-gw-modal-head { display: flex; align-items: center; justify-content: space-between; gap: 0.75rem; padding-bottom: 0.65rem; border-bottom: 1px solid var(--ges-border, var(--border-subtle)); }
        .ges-gw-modal-title { margin: 0; font-size: 1rem; font-weight: 700; color: var(--ges-text, var(--text-primary)); }
        .ges-gw-role-card-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 0.5rem; flex-wrap: wrap; }
        .ges-gw-role-id { font-family: var(--font-mono); font-size: 0.72rem; color: var(--text-muted); word-break: break-word; }
        .ges-gw-role-meta { display: flex; flex-wrap: wrap; gap: 0.35rem; align-items: center; }
        .ges-gw-role-quotas { display: grid; grid-template-columns: repeat(auto-fit, minmax(110px, 1fr)); gap: 0.4rem; }
        .ges-gw-quota-item { padding: 0.35rem 0.45rem; border-radius: var(--radius-sm); border: 1px solid var(--border-subtle); background: var(--bg-canvas); display: flex; flex-direction: column; gap: 0.1rem; font-size: 0.72rem; }
        .ges-gw-quota-item span:first-child { color: var(--text-muted); font-size: 0.64rem; text-transform: uppercase; letter-spacing: 0.03em; font-weight: 700; }
        .ges-gw-quota-item b { color: var(--text-primary); font-family: var(--font-mono); font-weight: 700; word-break: break-word; }
        .ges-gw-perm-label { display: flex; align-items: flex-start; gap: 0.45rem; cursor: pointer; min-width: 0; }
        .ges-gw-perm-label input { margin-top: 0.15rem; flex-shrink: 0; }
        .ges-gw-perm-text { display: flex; flex-direction: column; gap: 0.1rem; min-width: 0; }
        .ges-gw-perm-id { font-family: var(--font-mono); font-size: 0.7rem; color: var(--text-muted); word-break: break-word; }
        .ges-gw-perm-desc { font-size: 0.7rem; color: var(--text-muted); line-height: 1.35; }
        .ges-gw-user-perm-head { display: flex; align-items: center; gap: 0.45rem; flex-wrap: wrap; }
        .ges-gw-sc-card { gap: 0.85rem; }
        .ges-gw-sc-kpi-wrap { display: flex; flex-direction: column; gap: 0.45rem; }
        .ges-gw-sc-kpi-head { display: flex; align-items: center; justify-content: space-between; gap: 0.5rem; flex-wrap: wrap; }
        .ges-gw-sc-kpi-label { font-size: 0.7rem; font-weight: 700; text-transform: uppercase; letter-spacing: 0.04em; color: var(--text-muted); }
        .ges-gw-sc-audit-link {
            display: inline-flex; align-items: center; gap: 0.25rem;
            font-size: 0.72rem; font-weight: 600; color: var(--brand);
            text-decoration: none; white-space: nowrap;
        }
        .ges-gw-sc-audit-link:hover { text-decoration: underline; }
        .ges-gw-sc-audit-link:focus-visible { outline: 2px solid color-mix(in oklab, var(--brand) 35%, transparent); outline-offset: 2px; border-radius: var(--radius-sm); }
        .ges-gw-sc-kpi-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); gap: 0.5rem; }
        .ges-gw-sc-kpi {
            padding: 0.55rem 0.65rem; border-radius: var(--radius-sm);
            border: 1px solid var(--border-subtle); background: var(--bg-canvas);
            display: flex; flex-direction: column; gap: 0.18rem; min-width: 0;
        }
        .ges-gw-sc-kpi-name { font-size: 0.69rem; font-weight: 600; color: var(--text-muted); line-height: 1.3; }
        .ges-gw-sc-kpi-val { font-family: var(--font-mono); font-size: 1.02rem; font-weight: 700; color: var(--text-primary); line-height: 1.2; word-break: break-word; }
        .ges-gw-sc-kpi-val.is-accent { color: var(--success); }
        .ges-gw-sc-kpi-sub { font-size: 0.68rem; color: var(--text-muted); font-family: var(--font-mono); }
        .ges-gw-sc-check-wrap { display: flex; flex-direction: column; gap: 0.3rem; justify-content: center; }
        .ges-gw-sc-check-wrap .ges-gw-check { padding-top: 0.25rem; }
        @media (max-width: 760px) { .ges-gw-form-grid { grid-template-columns: 1fr; } }
    `;
    document.head.appendChild(style);
}

function isBusy(key) {
    return Boolean(state.busy[key]);
}

function isFieldLocked(field) {
    return state.lockSet instanceof Set && state.lockSet.has(field);
}

function lockBadgeHtml(field) {
    if (!isFieldLocked(field)) return '';
    return `<span class="ges-gw-lock-badge" title="${esc(tr('settings.lockedByEnv'))}"><i class="fa-solid fa-lock" aria-hidden="true"></i> ${esc(tr('settings.lockedBadge'))}</span>`;
}

function renderAlert(message, kind = 'err') {
    if (!message) return '';
    const cls = kind === 'info' ? 'ges-gw-alert-info' : (kind === 'warn' ? 'ges-gw-alert-warn' : 'ges-gw-alert-err');
    return `<div class="ges-gw-alert ${cls}" role="alert">${esc(message)}</div>`;
}

function healthBadgeClass(status) {
    const s = String(status || '').toLowerCase();
    if (s === 'healthy' || s === 'ok' || s === 'up' || s === 'reachable') return 'ges-gw-badge-ok';
    if (s === 'unhealthy' || s === 'error' || s === 'down' || s === 'failed') return 'ges-gw-badge-danger';
    return 'ges-gw-badge-warn';
}

function queueBadgeClass(q) {
    if (!q) return '';
    const active = Number(q.active_slots) || 0;
    const max = Number(q.max_concurrent_requests) || 0;
    const queued = Number(q.queued_waiters) || 0;
    if (max > 0 && active >= max) return 'ges-gw-badge-warn';
    if (queued > 0) return 'ges-gw-badge-info';
    return 'ges-gw-badge-ok';
}

function enabledBadge(enabled) {
    return enabled
        ? `<span class="ges-gw-badge ges-gw-badge-ok">${esc(tr('common.enabled'))}</span>`
        : `<span class="ges-gw-badge ges-gw-badge-danger">${esc(tr('common.disabled'))}</span>`;
}

function renderSyncResults() {
    const ids = Object.keys(state.syncResults);
    if (!ids.length) return '';
    const sections = ids.map((upstreamId) => {
        const result = state.syncResults[upstreamId] || { discovered: [] };
        const items = Array.isArray(result.discovered) ? result.discovered : [];
        const rows = items.length
            ? items.map((item) => `
                <div class="ges-gw-sync-row">
                    <div>
                        <div class="ges-gw-item-title">${esc(item.modelId)}</div>
                        ${item.suggestedAlias ? `<div class="ges-gw-hint">${esc(item.suggestedAlias)}</div>` : ''}
                    </div>
                    <button type="button" class="ges-gw-btn ges-gw-btn-sm" data-action="use-sync-model"
                        data-upstream-id="${esc(upstreamId)}"
                        data-model-name="${esc(item.modelId)}"
                        data-suggested-alias="${esc(item.suggestedAlias || '')}">
                        <i class="fa-solid fa-plus" aria-hidden="true"></i> ${esc(tr('upstream.useModel'))}
                    </button>
                </div>
            `).join('')
            : `<div class="ges-gw-empty">${esc(tr('upstream.syncEmpty'))}</div>`;
        return `
            <div class="ges-gw-card">
                <div class="ges-gw-card-head">
                    <h4>${esc(tr('upstream.syncTitle'))} · ${esc(upstreamId)}</h4>
                    <span class="ges-gw-count">${esc(String(items.length))}</span>
                </div>
                <div class="ges-gw-sync-list">${rows}</div>
            </div>
        `;
    }).join('');
    return `<div class="ges-gw-item-list">${sections}</div>`;
}

function renderUpstreamCard(upstream, queueInfo) {
    const id = asString(upstream.upstream_id);
    const enabled = toBool(upstream.is_enabled, true);
    const health = asString(upstream.health_status, 'unknown');
    const maskedKey = asString(
        upstream.masked_api_key
        ?? upstream.api_key_masked
        ?? upstream.masked_key
        ?? upstream.api_key
        ?? upstream.api_key_preview
        ?? ''
    );
    const testResult = state.testResults[id];
    const testKey = `test:${id}`;
    const syncKey = `sync:${id}`;
    const queueBadge = queueInfo
        ? `<span class="ges-gw-badge ${queueBadgeClass(queueInfo)}">${esc(tr('queue.active'))} ${esc(String(queueInfo.active_slots))}/${esc(String(queueInfo.max_concurrent_requests))} · ${esc(tr('queue.queued'))} ${esc(String(queueInfo.queued_waiters))}/${esc(String(queueInfo.max_queue_size))}</span>`
        : `<span class="ges-gw-badge">${esc(tr('common.unknown'))}</span>`;
    return `
        <div class="ges-gw-item">
            <div class="ges-gw-item-head">
                <div>
                    <div class="ges-gw-item-title">${esc(upstream.display_name || id)}</div>
                    <div class="ges-gw-hint">${esc(id)} · ${esc(asString(upstream.provider_type, 'lmstudio'))}</div>
                </div>
                <div class="ges-gw-actions">
                    ${enabledBadge(enabled)}
                    <span class="ges-gw-badge ${healthBadgeClass(health)}">${esc(health || tr('common.unknown'))}</span>
                    ${queueBadge}
                </div>
            </div>
            <div class="ges-gw-item-meta">
                <span>${esc(tr('upstream.baseUrl'))}: <b>${esc(asString(upstream.base_url))}</b></span>
                <span>${esc(tr('upstream.maskedKey'))}: <b>${esc(maskedKey || tr('common.none'))}</b></span>
                <span>${esc(tr('upstream.lastProbe'))}: <b>${esc(formatTs(upstream.last_probe_at))}</b></span>
                <span>${esc(tr('upstream.maxConcurrent'))}: <b>${esc(asString(upstream.max_concurrent_requests, '—'))}</b></span>
                <span>${esc(tr('upstream.perUserConcurrent'))}: <b>${esc(asString(upstream.max_concurrent_per_user, '—'))}</b></span>
                <span>${esc(tr('upstream.perUserQueue'))}: <b>${esc(asString(upstream.max_queued_per_user, '—'))}</b></span>
                <span>${esc(tr('upstream.minInterval'))}: <b>${esc(asString(upstream.min_request_interval_ms, '—'))}</b></span>
                <span>${esc(tr('upstream.maxQueue'))}: <b>${esc(asString(upstream.max_queue_size, '—'))}</b></span>
            </div>
            ${upstream.last_probe_error ? `<div class="ges-gw-alert ges-gw-alert-warn">${esc(String(upstream.last_probe_error))}</div>` : ''}
            ${testResult ? `<div class="ges-gw-hint">${esc(tr('upstream.lastResult'))}: ${esc(testResult)}</div>` : ''}
            <div class="ges-gw-actions">
                <button type="button" class="ges-gw-btn ges-gw-btn-sm" data-action="test-upstream" data-upstream-id="${esc(id)}" ${isBusy(testKey) ? 'disabled' : ''}>
                    <i class="fa-solid fa-plug-circle-check" aria-hidden="true"></i> ${esc(isBusy(testKey) ? tr('upstream.testing') : tr('upstream.test'))}
                </button>
                <button type="button" class="ges-gw-btn ges-gw-btn-sm" data-action="sync-upstream" data-upstream-id="${esc(id)}" ${isBusy(syncKey) ? 'disabled' : ''}>
                    <i class="fa-solid fa-arrows-rotate" aria-hidden="true"></i> ${esc(isBusy(syncKey) ? tr('upstream.syncing') : tr('upstream.sync'))}
                </button>
                <button type="button" class="ges-gw-btn ges-gw-btn-sm" data-action="edit-upstream" data-upstream-id="${esc(id)}">
                    <i class="fa-solid fa-pen" aria-hidden="true"></i> ${esc(tr('common.edit'))}
                </button>
                <button type="button" class="ges-gw-btn ges-gw-btn-sm ges-gw-btn-danger" data-action="delete-upstream" data-upstream-id="${esc(id)}">
                    <i class="fa-solid fa-trash" aria-hidden="true"></i> ${esc(tr('common.delete'))}
                </button>
            </div>
        </div>
    `;
}

function renderUpstreamsPanel() {
    const draft = state.upstreamDraft;
    const editing = Boolean(state.editingUpstreamId);
    const queueMap = new Map();
    state.queueStatus.forEach((item) => {
        if (item && item.upstream_id) queueMap.set(item.upstream_id, item);
    });
    const upstreamRows = state.upstreams.length
        ? state.upstreams.map((upstream) => {
            const id = asString(upstream && upstream.upstream_id);
            return renderUpstreamCard(upstream || {}, queueMap.get(id));
        }).join('')
        : `<div class="ges-gw-empty">${esc(tr('upstream.empty'))}</div>`;
    const queueCards = state.queueStatus.length
        ? state.queueStatus.map((q) => `
            <div class="ges-gw-queue-card">
                <div class="ges-gw-card-head">
                    <div class="ges-gw-item-title">${esc(q.upstream_id || tr('common.unknown'))}</div>
                    <span class="ges-gw-badge ${queueBadgeClass(q)}">${esc(tr('queue.active'))} ${esc(String(q.active_slots))}/${esc(String(q.max_concurrent_requests))}</span>
                </div>
                <div class="ges-gw-item-meta">
                    <span>${esc(tr('queue.queued'))}: <b>${esc(String(q.queued_waiters))}/${esc(String(q.max_queue_size))}</b></span>
                    <span>${esc(tr('queue.users'))}: <b>${esc(String(q.users_waiting))}</b></span>
                </div>
            </div>
        `).join('')
        : `<div class="ges-gw-empty">${esc(tr('queue.empty'))}</div>`;

    return `
        <div class="ges-gw-panel ${state.activePanel === 'upstreams' ? 'is-active' : ''}" id="${PANEL_IDS.upstreams}" role="tabpanel" aria-labelledby="${TAB_IDS.upstreams}">
            ${renderAlert(state.errors.upstreams, 'err')}
            ${renderAlert(state.formErrors.upstream, 'err')}
            <form id="ges-gw-upstream-form" class="ges-gw-card ges-gw-form" data-form="upstream">
                <div class="ges-gw-card-head">
                    <h3>${esc(editing ? tr('upstream.formEdit') : tr('upstream.formAdd'))}</h3>
                    ${editing ? `<span class="ges-gw-badge ges-gw-badge-info">${esc(state.editingUpstreamId)}</span>` : ''}
                </div>
                <div class="ges-gw-form-grid">
                    <div class="ges-gw-field">
                        <label for="ges-gw-upstream-id">${esc(tr('upstream.id'))}</label>
                        <input class="ges-gw-input" id="ges-gw-upstream-id" type="text" data-form-field="upstream_id"
                            value="${esc(draft.upstream_id)}" placeholder="macmini-m5" ${editing ? 'readonly' : ''} autocomplete="off">
                        <span class="ges-gw-hint">${esc(tr('upstream.idHint'))}</span>
                    </div>
                    <div class="ges-gw-field">
                        <label for="ges-gw-upstream-display-name">${esc(tr('upstream.displayName'))}</label>
                        <input class="ges-gw-input" id="ges-gw-upstream-display-name" type="text" data-form-field="display_name"
                            value="${esc(draft.display_name)}" placeholder="Mac Mini M5 Pro LM Studio" autocomplete="off">
                    </div>
                    <div class="ges-gw-field">
                        <label for="ges-gw-upstream-base-url">${esc(tr('upstream.baseUrl'))}</label>
                        <input class="ges-gw-input" id="ges-gw-upstream-base-url" type="text" data-form-field="base_url"
                            value="${esc(draft.base_url)}" placeholder="http://192.168.80.50:1234/v1" autocomplete="off">
                    </div>
                    <div class="ges-gw-field">
                        <label for="ges-gw-upstream-api-key">${esc(tr('upstream.apiKey'))}</label>
                        <input class="ges-gw-input" id="ges-gw-upstream-api-key" type="password" data-form-field="api_key"
                            value="${esc(draft.api_key)}" autocomplete="new-password">
                        <span class="ges-gw-hint">${esc(editing ? tr('upstream.apiKeyEditHint') : tr('upstream.apiKeyCreateHint'))}</span>
                    </div>
                    <div class="ges-gw-field">
                        <label for="ges-gw-upstream-provider-type">${esc(tr('upstream.providerType'))}</label>
                        <input class="ges-gw-input" id="ges-gw-upstream-provider-type" type="text" data-form-field="provider_type"
                            value="${esc(draft.provider_type)}" placeholder="lmstudio" autocomplete="off">
                    </div>
                    <div class="ges-gw-field">
                        <label for="ges-gw-upstream-max-concurrent">${esc(tr('upstream.maxConcurrent'))}</label>
                        <input class="ges-gw-input" id="ges-gw-upstream-max-concurrent" type="number" min="1" max="16" data-form-field="max_concurrent_requests"
                            value="${esc(draft.max_concurrent_requests)}">
                    </div>
                    <div class="ges-gw-field">
                        <label for="ges-gw-upstream-per-user-concurrent">${esc(tr('upstream.perUserConcurrent'))}</label>
                        <input class="ges-gw-input" id="ges-gw-upstream-per-user-concurrent" type="number" min="1" max="32" data-form-field="max_concurrent_per_user"
                            value="${esc(draft.max_concurrent_per_user)}">
                    </div>
                    <div class="ges-gw-field">
                        <label for="ges-gw-upstream-per-user-queue">${esc(tr('upstream.perUserQueue'))}</label>
                        <input class="ges-gw-input" id="ges-gw-upstream-per-user-queue" type="number" min="0" max="100" data-form-field="max_queued_per_user"
                            value="${esc(draft.max_queued_per_user)}">
                    </div>
                    <div class="ges-gw-field">
                        <label for="ges-gw-upstream-min-interval">${esc(tr('upstream.minInterval'))}</label>
                        <input class="ges-gw-input" id="ges-gw-upstream-min-interval" type="number" min="0" max="60000" data-form-field="min_request_interval_ms"
                            value="${esc(draft.min_request_interval_ms)}">
                    </div>
                    <div class="ges-gw-field">
                        <label for="ges-gw-upstream-max-queue">${esc(tr('upstream.maxQueue'))}</label>
                        <input class="ges-gw-input" id="ges-gw-upstream-max-queue" type="number" min="0" max="200" data-form-field="max_queue_size"
                            value="${esc(draft.max_queue_size)}">
                    </div>
                    <div class="ges-gw-field">
                        <label for="ges-gw-upstream-queue-timeout">${esc(tr('upstream.queueTimeout'))}</label>
                        <input class="ges-gw-input" id="ges-gw-upstream-queue-timeout" type="number" min="1" max="600" data-form-field="queue_timeout_seconds"
                            value="${esc(draft.queue_timeout_seconds)}">
                    </div>
                    <div class="ges-gw-field">
                        <label for="ges-gw-upstream-request-timeout">${esc(tr('upstream.requestTimeout'))}</label>
                        <input class="ges-gw-input" id="ges-gw-upstream-request-timeout" type="number" min="5" max="900" data-form-field="request_timeout_seconds"
                            value="${esc(draft.request_timeout_seconds)}">
                    </div>
                    <div class="ges-gw-field">
                        <label for="ges-gw-upstream-priority">${esc(tr('upstream.priority'))}</label>
                        <input class="ges-gw-input" id="ges-gw-upstream-priority" type="number" min="1" max="9999" data-form-field="priority"
                            value="${esc(draft.priority)}">
                    </div>
                    <div class="ges-gw-field">
                        <label class="ges-gw-check" for="ges-gw-upstream-enabled">
                            <input id="ges-gw-upstream-enabled" type="checkbox" data-form-field="is_enabled" ${draft.is_enabled ? 'checked' : ''}>
                            ${esc(tr('upstream.enabled'))}
                        </label>
                    </div>
                </div>
                <div class="ges-gw-form-actions">
                    <button type="submit" class="ges-gw-btn ges-gw-btn-primary" id="ges-gw-upstream-submit" ${isBusy('save-upstream') ? 'disabled' : ''}>
                        <i class="fa-solid fa-floppy-disk" aria-hidden="true"></i> ${esc(editing ? tr('common.save') : tr('upstream.formAdd'))}
                    </button>
                    <button type="button" class="ges-gw-btn" id="ges-gw-upstream-cancel" data-action="cancel-upstream-edit">
                        ${esc(tr('common.cancel'))}
                    </button>
                </div>
            </form>

            <div class="ges-gw-card">
                <div class="ges-gw-card-head">
                    <div>
                        <h3>${esc(tr('upstream.title'))}</h3>
                        <div class="ges-gw-hint">${esc(tr('upstream.subtitle'))}</div>
                    </div>
                    <span class="ges-gw-count">${esc(String(state.upstreams.length))}</span>
                </div>
                ${state.loading.upstreams ? `<div class="ges-gw-loading">${esc(tr('common.loading'))}</div>` : ''}
                <div class="ges-gw-item-list">${upstreamRows}</div>
            </div>

            <div class="ges-gw-card">
                <div class="ges-gw-card-head">
                    <div>
                        <h3>${esc(tr('queue.title'))}</h3>
                        ${state.queueLoadedAt ? `<div class="ges-gw-hint">${esc(tr('queue.updated'))}: ${esc(state.queueLoadedAt)}</div>` : ''}
                    </div>
                    <button type="button" class="ges-gw-btn ges-gw-btn-sm" id="ges-gw-queue-refresh" data-action="refresh-queue" ${isBusy('queue') ? 'disabled' : ''}>
                        <i class="fa-solid fa-rotate" aria-hidden="true"></i> ${esc(tr('queue.refresh'))}
                    </button>
                </div>
                ${state.loading.queue ? `<div class="ges-gw-loading">${esc(tr('common.loading'))}</div>` : ''}
                <div class="ges-gw-queue-grid">${queueCards}</div>
            </div>

            ${renderSyncResults()}
        </div>
    `;
}

function renderLivePanel() {
    const snap = state.liveSessions || emptyLiveSnapshot();
    const summary = snap.summary || emptyLiveSnapshot().summary;
    const refreshMs = Number(state.liveRefreshMs) || 0;
    const refreshOptions = [
        [0, tr('live.off')],
        [2000, '2s'],
        [5000, '5s']
    ];
    const kpis = [
        { label: tr('live.activeCalls'), value: summary.total_active },
        { label: tr('live.queuedCalls'), value: summary.total_queued },
        { label: tr('live.activeUsers'), value: summary.active_users },
        { label: tr('live.spamBlocked'), value: summary.total_spam_rejected }
    ];
    const perUserRows = snap.per_user.length
        ? snap.per_user.map((user) => {
            const username = asString(user.username);
            const busyKey = `cancel-user:${username}`;
            const projects = user.project_ids.length ? user.project_ids.join(', ') : '—';
            const clientTypes = user.client_types.length
                ? user.client_types.map(ct => `<span class="ges-gw-badge">${esc(ct)}</span>`).join(' ')
                : '—';
            return `
                <tr>
                    <td>
                        <div class="ges-gw-item-title">${esc(username || '—')}</div>
                        ${user.role ? `<div class="ges-gw-hint">${esc(user.role)}</div>` : ''}
                    </td>
                    <td>${esc(projects)}</td>
                    <td><b>${esc(String(user.active_count))}</b> / ${esc(limitValueText(user.max_concurrent_limit))}</td>
                    <td><b>${esc(String(user.queued_count))}</b> / ${esc(limitValueText(user.max_queued_limit))}</td>
                    <td>${esc(String(user.total_in_flight))}</td>
                    <td>${esc(formatMs(user.min_interval_ms))}</td>
                    <td>${spamCountPillHtml(user.spam_rejected_count)}</td>
                    <td>${clientTypes}</td>
                    <td>
                        <button type="button" class="ges-gw-btn ges-gw-btn-sm ges-gw-btn-danger"
                            data-action="cancel-user-sessions" data-username="${esc(username)}"
                            ${isBusy(busyKey) ? 'disabled' : ''}>
                            <i class="fa-solid fa-ban" aria-hidden="true"></i> ${esc(tr('live.killAll'))}
                        </button>
                    </td>
                </tr>
            `;
        }).join('')
        : `<tr><td colspan="9"><div class="ges-gw-empty">${esc(tr('live.noUsers'))}</div></td></tr>`;

    const sessionRows = snap.sessions.length
        ? snap.sessions.map((session) => {
            const requestId = asString(session.request_id);
            const busyKey = `cancel-request:${requestId}`;
            const clientBits = [session.client_type, session.device_id, session.client_ip].filter(Boolean);
            const clientHtml = clientBits.length
                ? `<div>${esc(clientBits[0])}</div>${clientBits.slice(1).map(bit => `<div class="ges-gw-hint">${esc(bit)}</div>`).join('')}`
                : `<span class="ges-gw-hint">—</span>`;
            const modelBits = [session.model_alias, session.key_alias, session.upstream_id].filter(Boolean);
            const modelHtml = modelBits.length
                ? `<div>${esc(modelBits[0])}</div>${modelBits.slice(1).map(bit => `<div class="ges-gw-hint">${esc(bit)}</div>`).join('')}`
                : `<span class="ges-gw-hint">—</span>`;
            return `
                <tr>
                    <td class="ges-gw-mono">${esc(requestId || '—')}</td>
                    <td>
                        <div>${esc(session.username || '—')}</div>
                        ${session.role ? `<div class="ges-gw-hint">${esc(session.role)}</div>` : ''}
                    </td>
                    <td>${esc(session.project_id || '—')}</td>
                    <td>${modelHtml}</td>
                    <td>${clientHtml}</td>
                    <td>${liveStateBadgeHtml(session.state)}</td>
                    <td>
                        <div>${esc(tr('live.elapsed'))}: <b>${esc(formatMs(session.elapsed_ms))}</b></div>
                        <div class="ges-gw-hint">${esc(tr('live.wait'))}: ${esc(formatMs(session.queue_wait_ms))}</div>
                    </td>
                    <td>${esc(toBool(session.stream, false) ? tr('common.yes') : tr('common.no'))}</td>
                    <td>
                        <button type="button" class="ges-gw-btn ges-gw-btn-sm ges-gw-btn-danger"
                            data-action="cancel-live-session" data-request-id="${esc(requestId)}"
                            ${isBusy(busyKey) ? 'disabled' : ''}>
                            <i class="fa-solid fa-xmark" aria-hidden="true"></i> ${esc(tr('live.cancel'))}
                        </button>
                    </td>
                </tr>
            `;
        }).join('')
        : `<tr><td colspan="9"><div class="ges-gw-empty">${esc(tr('live.noSessions'))}</div></td></tr>`;

    return `
        <div class="ges-gw-panel ${state.activePanel === 'live' ? 'is-active' : ''}" id="${PANEL_IDS.live}" role="tabpanel" aria-labelledby="${TAB_IDS.live}">
            ${renderAlert(state.errors.live, 'err')}
            <div class="ges-gw-card">
                <div class="ges-gw-card-head">
                    <div>
                        <h3>${esc(tr('live.title'))}</h3>
                        <div class="ges-gw-hint">${esc(tr('live.subtitle'))}</div>
                        ${state.liveLoadedAt ? `<div class="ges-gw-hint">${esc(tr('live.updated'))}: ${esc(state.liveLoadedAt)}</div>` : ''}
                    </div>
                    <div class="ges-gw-actions">
                        <div class="ges-gw-field" style="min-width:140px;">
                            <label for="ges-gw-live-refresh-select">${esc(tr('live.autoRefresh'))}</label>
                            <select class="ges-gw-select" id="ges-gw-live-refresh-select" data-role="live-refresh-select">
                                ${refreshOptions.map(([value, label]) => `<option value="${esc(String(value))}"${refreshMs === value ? ' selected' : ''}>${esc(label)}</option>`).join('')}
                            </select>
                        </div>
                        <button type="button" class="ges-gw-btn ges-gw-btn-primary" id="ges-gw-live-refresh-btn"
                            data-action="refresh-live" ${state.loading.live ? 'disabled' : ''}>
                            <i class="fa-solid fa-rotate" aria-hidden="true"></i> ${esc(tr('live.refreshNow'))}
                        </button>
                    </div>
                </div>
                <div class="ges-gw-kv-grid">
                    ${kpis.map(kpi => `
                        <div class="ges-gw-kv">
                            <span>${esc(kpi.label)}</span>
                            <b>${esc(String(kpi.value))}</b>
                        </div>
                    `).join('')}
                </div>
            </div>

            <div class="ges-gw-card">
                <div class="ges-gw-card-head">
                    <h3>${esc(tr('live.perUserTitle'))}</h3>
                    <span class="ges-gw-count">${esc(String(snap.per_user.length))}</span>
                </div>
                <div class="ges-gw-table-wrap">
                    <table class="ges-gw-table">
                        <thead>
                            <tr>
                                <th>${esc(tr('live.colUser'))}</th>
                                <th>${esc(tr('live.colProjects'))}</th>
                                <th>${esc(tr('live.colActiveLimit'))}</th>
                                <th>${esc(tr('live.colQueuedLimit'))}</th>
                                <th>${esc(tr('live.colInFlight'))}</th>
                                <th>${esc(tr('live.colInterval'))}</th>
                                <th>${esc(tr('live.colSpam'))}</th>
                                <th>${esc(tr('live.colClientTypes'))}</th>
                                <th>${esc(tr('live.colActions'))}</th>
                            </tr>
                        </thead>
                        <tbody>${perUserRows}</tbody>
                    </table>
                </div>
            </div>

            <div class="ges-gw-card">
                <div class="ges-gw-card-head">
                    <h3>${esc(tr('live.sessionsTitle'))}</h3>
                    <span class="ges-gw-count">${esc(String(snap.sessions.length))}</span>
                </div>
                <div class="ges-gw-table-wrap">
                    <table class="ges-gw-table">
                        <thead>
                            <tr>
                                <th>${esc(tr('live.colRequestId'))}</th>
                                <th>${esc(tr('live.colUser'))}</th>
                                <th>${esc(tr('live.colProject'))}</th>
                                <th>${esc(tr('live.colModel'))}</th>
                                <th>${esc(tr('live.colClientDevice'))}</th>
                                <th>${esc(tr('live.colState'))}</th>
                                <th>${esc(tr('live.colElapsedWait'))}</th>
                                <th>${esc(tr('live.colStream'))}</th>
                                <th>${esc(tr('live.colActions'))}</th>
                            </tr>
                        </thead>
                        <tbody>${sessionRows}</tbody>
                    </table>
                </div>
            </div>
        </div>
    `;
}

function renderAliasesPanel() {
    const draft = state.aliasDraft;
    const editing = Boolean(state.editingAliasId);
    const upstreamOptions = state.upstreams.map((u) => {
        const id = asString(u && u.upstream_id);
        return { value: id, label: `${asString(u && u.display_name) || id} (${id})` };
    });
    if (draft.upstream_id && !upstreamOptions.some(opt => opt.value === draft.upstream_id)) {
        upstreamOptions.push({ value: draft.upstream_id, label: draft.upstream_id });
    }
    const upstreamSelect = [
        `<option value="">${esc(tr('alias.pickUpstream'))}</option>`,
        ...upstreamOptions.map(opt => `<option value="${esc(opt.value)}"${opt.value === draft.upstream_id ? ' selected' : ''}>${esc(opt.label)}</option>`)
    ].join('');
    const tierOptions = ['trainee', 'developer', 'ba', 'qc', 'pm', 'tech_lead', 'admin'];
    const typeOptions = ['chat', 'embedding'];
    const listHtml = state.models.length
        ? state.models.map((model) => {
            const m = model && typeof model === 'object' ? model : {};
            const aliasId = asString(m.alias_id);
            const enabled = toBool(m.is_enabled, true);
            return `
                <div class="ges-gw-item">
                    <div class="ges-gw-item-head">
                        <div>
                            <div class="ges-gw-item-title">${esc(aliasId)}</div>
                            <div class="ges-gw-hint">${esc(asString(m.display_name) || aliasId)}</div>
                        </div>
                        <div class="ges-gw-actions">
                            ${enabledBadge(enabled)}
                            <span class="ges-gw-badge${asString(m.model_type, 'chat') === 'embedding' ? ' ges-gw-badge-info' : ''}">${esc(asString(m.model_type, 'chat'))}</span>
                        </div>
                    </div>
                    <div class="ges-gw-item-meta">
                        <span>${esc(tr('alias.upstream'))}: <b>${esc(asString(m.upstream_id))}</b></span>
                        <span>${esc(tr('alias.rawModel'))}: <b>${esc(asString(m.upstream_model_name))}</b></span>
                        <span>${esc(tr('alias.contextLength'))}: <b>${esc(asString(m.context_length, '—'))}</b></span>
                        <span>${esc(tr('alias.maxInput'))}: <b>${esc(asString(m.max_input_tokens, '—'))}</b></span>
                        <span>${esc(tr('alias.minRoleTier'))}: <b>${esc(asString(m.min_role_tier, 'trainee'))}</b></span>
                        <span>${esc(tr('alias.supportsTools'))}: <b>${esc(toBool(m.supports_tools, true) ? tr('common.yes') : tr('common.no'))}</b></span>
                        <span>${esc(tr('alias.supportsVision'))}: <b>${esc(toBool(m.supports_vision, false) ? tr('common.yes') : tr('common.no'))}</b></span>
                    </div>
                    <div class="ges-gw-actions">
                        <button type="button" class="ges-gw-btn ges-gw-btn-sm" data-action="edit-alias" data-alias-id="${esc(aliasId)}">
                            <i class="fa-solid fa-pen" aria-hidden="true"></i> ${esc(tr('common.edit'))}
                        </button>
                        <button type="button" class="ges-gw-btn ges-gw-btn-sm ges-gw-btn-danger" data-action="delete-alias" data-alias-id="${esc(aliasId)}">
                            <i class="fa-solid fa-trash" aria-hidden="true"></i> ${esc(tr('common.delete'))}
                        </button>
                    </div>
                </div>
            `;
        }).join('')
        : `<div class="ges-gw-empty">${esc(tr('alias.empty'))}</div>`;

    return `
        <div class="ges-gw-panel ${state.activePanel === 'aliases' ? 'is-active' : ''}" id="${PANEL_IDS.aliases}" role="tabpanel" aria-labelledby="${TAB_IDS.aliases}">
            ${renderAlert(state.errors.aliases, 'err')}
            ${renderAlert(state.formErrors.alias, 'err')}
            <form id="ges-gw-alias-form" class="ges-gw-card ges-gw-form" data-form="alias">
                <div class="ges-gw-card-head">
                    <h3>${esc(editing ? tr('alias.formEdit') : tr('alias.formAdd'))}</h3>
                    ${editing ? `<span class="ges-gw-badge ges-gw-badge-info">${esc(state.editingAliasId)}</span>` : ''}
                </div>
                <div class="ges-gw-form-grid">
                    <div class="ges-gw-field">
                        <label for="ges-gw-alias-id">${esc(tr('alias.aliasId'))}</label>
                        <input class="ges-gw-input" id="ges-gw-alias-id" type="text" data-form-field="alias_id"
                            value="${esc(draft.alias_id)}" placeholder="ges-coder-fast" ${editing ? 'readonly' : ''} autocomplete="off">
                        <span class="ges-gw-hint">${esc(tr('alias.aliasIdHint'))}</span>
                    </div>
                    <div class="ges-gw-field">
                        <label for="ges-gw-alias-display-name">${esc(tr('alias.displayName'))}</label>
                        <input class="ges-gw-input" id="ges-gw-alias-display-name" type="text" data-form-field="display_name"
                            value="${esc(draft.display_name)}" placeholder="GES Coder Fast" autocomplete="off">
                    </div>
                    <div class="ges-gw-field">
                        <label for="ges-gw-alias-upstream-id">${esc(tr('alias.upstream'))}</label>
                        <select class="ges-gw-select" id="ges-gw-alias-upstream-id" data-form-field="upstream_id">
                            ${upstreamSelect}
                        </select>
                    </div>
                    <div class="ges-gw-field">
                        <label for="ges-gw-alias-upstream-model">${esc(tr('alias.upstreamModel'))}</label>
                        <input class="ges-gw-input" id="ges-gw-alias-upstream-model" type="text" data-form-field="upstream_model_name"
                            value="${esc(draft.upstream_model_name)}" placeholder="qwen2.5-coder-32b-instruct" autocomplete="off">
                    </div>
                    <div class="ges-gw-field">
                        <label for="ges-gw-alias-model-type">${esc(tr('alias.modelType'))}</label>
                        <select class="ges-gw-select" id="ges-gw-alias-model-type" data-form-field="model_type">
                            ${typeOptions.map(v => `<option value="${esc(v)}"${v === draft.model_type ? ' selected' : ''}>${esc(v === 'embedding' ? tr('alias.embedding') : tr('alias.chat'))}</option>`).join('')}
                        </select>
                    </div>
                    <div class="ges-gw-field">
                        <label for="ges-gw-alias-context-length">${esc(tr('alias.contextLength'))}</label>
                        <input class="ges-gw-input" id="ges-gw-alias-context-length" type="number" min="1" data-form-field="context_length"
                            value="${esc(draft.context_length)}">
                    </div>
                    <div class="ges-gw-field">
                        <label for="ges-gw-alias-max-input">${esc(tr('alias.maxInput'))}</label>
                        <input class="ges-gw-input" id="ges-gw-alias-max-input" type="number" min="1" data-form-field="max_input_tokens"
                            value="${esc(draft.max_input_tokens)}">
                    </div>
                    <div class="ges-gw-field">
                        <label for="ges-gw-alias-min-tier">${esc(tr('alias.minRoleTier'))}</label>
                        <select class="ges-gw-select" id="ges-gw-alias-min-tier" data-form-field="min_role_tier">
                            ${tierOptions.map(v => `<option value="${esc(v)}"${v === draft.min_role_tier ? ' selected' : ''}>${esc(v)}</option>`).join('')}
                        </select>
                    </div>
                    <div class="ges-gw-field">
                        <label class="ges-gw-check" for="ges-gw-alias-supports-tools">
                            <input id="ges-gw-alias-supports-tools" type="checkbox" data-form-field="supports_tools" ${draft.supports_tools ? 'checked' : ''}>
                            ${esc(tr('alias.supportsTools'))}
                        </label>
                    </div>
                    <div class="ges-gw-field">
                        <label class="ges-gw-check" for="ges-gw-alias-supports-vision">
                            <input id="ges-gw-alias-supports-vision" type="checkbox" data-form-field="supports_vision" ${draft.supports_vision ? 'checked' : ''}>
                            ${esc(tr('alias.supportsVision'))}
                        </label>
                    </div>
                    <div class="ges-gw-field">
                        <label class="ges-gw-check" for="ges-gw-alias-enabled">
                            <input id="ges-gw-alias-enabled" type="checkbox" data-form-field="is_enabled" ${draft.is_enabled ? 'checked' : ''}>
                            ${esc(tr('alias.enabled'))}
                        </label>
                    </div>
                </div>
                <div class="ges-gw-form-actions">
                    <button type="submit" class="ges-gw-btn ges-gw-btn-primary" id="ges-gw-alias-submit" ${isBusy('save-alias') ? 'disabled' : ''}>
                        <i class="fa-solid fa-floppy-disk" aria-hidden="true"></i> ${esc(editing ? tr('common.save') : tr('alias.formAdd'))}
                    </button>
                    <button type="button" class="ges-gw-btn" id="ges-gw-alias-cancel" data-action="cancel-alias-edit">
                        ${esc(tr('common.cancel'))}
                    </button>
                </div>
            </form>

            <div class="ges-gw-card">
                <div class="ges-gw-card-head">
                    <div>
                        <h3>${esc(tr('alias.title'))}</h3>
                        <div class="ges-gw-hint">${esc(tr('alias.subtitle'))}</div>
                    </div>
                    <span class="ges-gw-count">${esc(String(state.models.length))}</span>
                </div>
                ${state.loading.aliases ? `<div class="ges-gw-loading">${esc(tr('common.loading'))}</div>` : ''}
                <div class="ges-gw-item-list">${listHtml}</div>
            </div>
        </div>
    `;
}

function extractProjectIdFromValue(value) {
    if (typeof value === 'string') return value.trim();
    if (value && typeof value === 'object') {
        const pid = value.project_id ?? value.projectId ?? value.baseProject ?? value.id ?? '';
        return typeof pid === 'string' ? pid.trim() : '';
    }
    return '';
}

function addProjectIdValues(targetSet, value) {
    if (Array.isArray(value)) {
        value.forEach((item) => addProjectIdValues(targetSet, item));
        return;
    }
    if (typeof value === 'string') {
        value.split(',').forEach((part) => {
            const cleaned = part.trim();
            if (cleaned && cleaned !== '*' && cleaned !== '__none__') targetSet.add(cleaned);
        });
        return;
    }
    if (value && typeof value === 'object') {
        const cleaned = extractProjectIdFromValue(value);
        if (cleaned && cleaned !== '*' && cleaned !== '__none__') targetSet.add(cleaned);
    }
}

function getPBWorkbenchActiveProject() {
    const roots = [];
    if (typeof window !== 'undefined' && window.PBWorkbench) roots.push(window.PBWorkbench);
    if (workbench && !roots.includes(workbench)) roots.push(workbench);
    const candidates = [];
    roots.forEach((wb) => {
        if (!wb || typeof wb.getActiveProject !== 'function') return;
        try {
            const value = wb.getActiveProject();
            const pid = extractProjectIdFromValue(value);
            if (pid) candidates.push(pid);
        } catch (_) {
            // Best-effort only.
        }
    });
    return candidates;
}

function getActiveProjectIdForPolicy() {
    const candidates = [];
    try {
        if (typeof window !== 'undefined' && window.location) {
            const urlProj = String(new URLSearchParams(window.location.search).get('project') || '').trim();
            if (urlProj) candidates.push(urlProj);
        }
    } catch (_) {
        // Ignore malformed query string.
    }
    try {
        if (typeof document !== 'undefined') {
            const selectEl = document.getElementById('currentProject');
            const selectVal = selectEl ? String(selectEl.value || '').trim() : '';
            if (selectVal) candidates.push(selectVal);
        }
    } catch (_) {
        // Ignore DOM availability issues.
    }
    candidates.push(...getPBWorkbenchActiveProject());
    const explicit = candidates.filter((pid) => pid && pid !== '*');
    if (explicit.length > 0) {
        const nonDefaultExplicit = explicit.find((pid) => pid.toLowerCase() !== 'default');
        return nonDefaultExplicit || explicit[0] || '';
    }
    const fallback = [];
    if (state.contextProjectId) fallback.push(String(state.contextProjectId).trim());
    try {
        if (workbench && typeof workbench.getContext === 'function') {
            const ctx = workbench.getContext();
            const ctxProj = extractProjectIdFromValue(ctx || {});
            if (ctxProj) fallback.push(ctxProj);
        }
    } catch (_) {
        // Ignore context bridge errors.
    }
    const cleanedFallback = fallback.filter((pid) => pid && pid !== '*');
    const nonDefaultFallback = cleanedFallback.find((pid) => pid.toLowerCase() !== 'default');
    return nonDefaultFallback || cleanedFallback[0] || '';
}

function collectProjectIds() {
    const ids = new Set();
    const add = (value) => addProjectIdValues(ids, value);
    add(state.contextProjectId);
    try {
        if (typeof document !== 'undefined') {
            const selectEl = document.getElementById('currentProject');
            if (selectEl && selectEl.options) {
                Array.from(selectEl.options).forEach((opt) => {
                    const val = opt ? String(opt.value || '').trim() : '';
                    if (val) add(val);
                });
            }
        }
    } catch (_) {
        // Ignore DOM availability issues.
    }
    getPBWorkbenchActiveProject().forEach(add);
    if (workbench && typeof workbench.getAccount === 'function') {
        const account = workbench.getAccount();
        if (account && typeof account === 'object') {
            add(account.primary_project_id);
            add(account.allowed_projects);
            add(account.allowed_projects_json);
        }
    }
    (state.policyProjects || []).forEach(add);
    add(state.policyProject);
    if (!ids.size) ids.add('default');
    return Array.from(ids);
}

async function loadTopologyProjectIds() {
    if (!workbench || typeof workbench.apiFetch !== 'function') return [];
    try {
        const res = await workbench.apiFetch('/master/topology', { silentAuth: true });
        if (!res || !res.ok) return [];
        const data = await res.json();
        const projects = Array.isArray(data?.projects) ? data.projects : [];
        const ids = projects
            .map((proj) => extractProjectIdFromValue(proj))
            .filter((pid) => Boolean(pid));
        ids.forEach((pid) => {
            if (!state.policyProjects.includes(pid)) state.policyProjects.push(pid);
        });
        return ids;
    } catch (_) {
        return [];
    }
}

function seedPolicyProjectsFromLocalContext() {
    collectProjectIds().forEach((pid) => {
        if (pid && !state.policyProjects.includes(pid)) state.policyProjects.push(pid);
    });
}

function resolvePreferredPolicyProject() {
    const activeProject = getActiveProjectIdForPolicy();
    const current = String(state.policyProject || '').trim();
    if (current && current.toLowerCase() !== 'default') return current;
    if (activeProject && activeProject.toLowerCase() !== 'default') return activeProject;
    const nonDefault = (state.policyProjects || []).filter((pid) => pid && pid.toLowerCase() !== 'default');
    if (nonDefault.length > 0) return nonDefault[0];
    if (activeProject) return activeProject;
    return current || 'default';
}

async function refreshPolicyProjectsFromTopology() {
    if (!workbench || state.denied) return;
    try {
        seedPolicyProjectsFromLocalContext();
        await loadTopologyProjectIds();
        const activeProject = getActiveProjectIdForPolicy();
        if (activeProject) state.contextProjectId = activeProject;
        seedPolicyProjectsFromLocalContext();
        const desired = resolvePreferredPolicyProject();
        const projectChanged = desired !== state.policyProject;
        if (projectChanged) state.policyProject = desired;
        if (desired && !state.policyProjects.includes(desired)) state.policyProjects.push(desired);
        if (projectChanged) {
            await loadPolicy(desired);
        }
        if (state.activePanel === 'policies') render();
    } catch (_) {
        // Best-effort, non-fatal topology refresh.
    }
}

function renderPoliciesPanel() {
    const draft = state.policyDraft;
    const projectIds = collectProjectIds();
    const aliasIds = state.models.map(m => asString(m && m.alias_id)).filter(Boolean);
    const aliasHint = aliasIds.length ? aliasIds.join(', ') : tr('common.none');
    return `
        <div class="ges-gw-panel ${state.activePanel === 'policies' ? 'is-active' : ''}" id="${PANEL_IDS.policies}" role="tabpanel" aria-labelledby="${TAB_IDS.policies}">
            ${renderAlert(state.errors.policy, 'err')}
            ${renderAlert(state.formErrors.policy, 'err')}
            <div class="ges-gw-card">
                <div class="ges-gw-card-head">
                    <div>
                        <h3>${esc(tr('policy.title'))}</h3>
                        <div class="ges-gw-hint">${esc(tr('policy.subtitle'))}</div>
                    </div>
                    ${state.loading.policy ? `<span class="ges-gw-hint">${esc(tr('common.loading'))}</span>` : ''}
                </div>
                <div class="ges-gw-form-grid">
                    <div class="ges-gw-field">
                        <label for="ges-gw-policy-project-select">${esc(tr('policy.project'))}</label>
                        <select class="ges-gw-select" id="ges-gw-policy-project-select" data-role="policy-project-select">
                            ${projectIds.map((pid) => `<option value="${esc(pid)}"${pid === state.policyProject ? ' selected' : ''}>${esc(pid)}</option>`).join('')}
                        </select>
                    </div>
                    <div class="ges-gw-field">
                        <label for="ges-gw-policy-project-custom">${esc(tr('policy.customProject'))}</label>
                        <input class="ges-gw-input" id="ges-gw-policy-project-custom" type="text" data-role="custom-project-input"
                            value="${esc(state.customProjectInput)}" placeholder="ges-alpha" autocomplete="off">
                    </div>
                    <div class="ges-gw-field">
                        <label>&nbsp;</label>
                        <button type="button" class="ges-gw-btn" id="ges-gw-policy-load-custom-btn" data-action="load-custom-project" ${isBusy('policy') ? 'disabled' : ''}>
                            <i class="fa-solid fa-folder-open" aria-hidden="true"></i> ${esc(tr('policy.loadProject'))}
                        </button>
                    </div>
                </div>
                ${state.policyMissing ? renderAlert(tr('policy.missing'), 'info') : ''}
            </div>

            <form id="ges-gw-policy-form" class="ges-gw-card ges-gw-form" data-form="policy">
                <div class="ges-gw-card-head">
                    <h3>${esc(tr('policy.title'))} · ${esc(state.policyProject)}</h3>
                </div>
                <div class="ges-gw-form-grid">
                    <div class="ges-gw-field ges-gw-field-full">
                        <label class="ges-gw-check" for="ges-gw-policy-allow-all">
                            <input id="ges-gw-policy-allow-all" type="checkbox" data-form-field="allow_all_models" ${draft.allow_all_models ? 'checked' : ''}>
                            ${esc(tr('policy.allowAll'))}
                        </label>
                    </div>
                    <div class="ges-gw-field ges-gw-field-full">
                        <label for="ges-gw-policy-allowed-models">${esc(tr('policy.allowedModels'))}</label>
                        <textarea class="ges-gw-textarea" id="ges-gw-policy-allowed-models" rows="3" data-form-field="allowed_models">${esc(draft.allowed_models)}</textarea>
                        <span class="ges-gw-hint">${esc(tr('policy.allowedModelsHint'))}: ${esc(aliasHint)}</span>
                    </div>
                    <div class="ges-gw-field">
                        <label for="ges-gw-policy-max-rpm">${esc(tr('policy.maxRpm'))}</label>
                        <input class="ges-gw-input" id="ges-gw-policy-max-rpm" type="number" min="0" data-form-field="max_rpm_limit"
                            value="${esc(draft.max_rpm_limit)}">
                    </div>
                    <div class="ges-gw-field">
                        <label for="ges-gw-policy-max-tpm">${esc(tr('policy.maxTpm'))}</label>
                        <input class="ges-gw-input" id="ges-gw-policy-max-tpm" type="number" min="0" data-form-field="max_tpm_limit"
                            value="${esc(draft.max_tpm_limit)}">
                    </div>
                    <div class="ges-gw-field">
                        <label for="ges-gw-policy-max-daily">${esc(tr('policy.maxDaily'))}</label>
                        <input class="ges-gw-input" id="ges-gw-policy-max-daily" type="number" min="0" data-form-field="max_daily_token_limit"
                            value="${esc(draft.max_daily_token_limit)}">
                    </div>
                    <div class="ges-gw-field">
                        <label for="ges-gw-policy-project-daily">${esc(tr('policy.projectDaily'))}</label>
                        <input class="ges-gw-input" id="ges-gw-policy-project-daily" type="number" min="0" data-form-field="project_daily_token_limit"
                            value="${esc(draft.project_daily_token_limit)}">
                    </div>
                    <div class="ges-gw-field">
                        <label for="ges-gw-policy-max-concurrent">${esc(tr('policy.maxConcurrent'))}</label>
                        <input class="ges-gw-input" id="ges-gw-policy-max-concurrent" type="number" min="1" max="16" data-form-field="max_concurrent_requests"
                            value="${esc(draft.max_concurrent_requests)}">
                    </div>
                    <div class="ges-gw-field">
                        <label for="ges-gw-policy-per-user-concurrent">${esc(tr('policy.perUserConcurrent'))}</label>
                        <input class="ges-gw-input" id="ges-gw-policy-per-user-concurrent" type="number" min="1" max="32" data-form-field="max_concurrent_per_user"
                            value="${esc(draft.max_concurrent_per_user)}">
                    </div>
                    <div class="ges-gw-field">
                        <label for="ges-gw-policy-per-user-queue">${esc(tr('policy.perUserQueue'))}</label>
                        <input class="ges-gw-input" id="ges-gw-policy-per-user-queue" type="number" min="0" max="100" data-form-field="max_queued_per_user"
                            value="${esc(draft.max_queued_per_user)}">
                    </div>
                    <div class="ges-gw-field">
                        <label for="ges-gw-policy-min-interval">${esc(tr('policy.minInterval'))}</label>
                        <input class="ges-gw-input" id="ges-gw-policy-min-interval" type="number" min="0" max="60000" data-form-field="min_request_interval_ms"
                            value="${esc(draft.min_request_interval_ms)}">
                    </div>
                    <div class="ges-gw-field">
                        <label for="ges-gw-policy-max-ttl">${esc(tr('policy.maxKeyTtl'))}</label>
                        <input class="ges-gw-input" id="ges-gw-policy-max-ttl" type="number" min="1" max="3650" data-form-field="max_key_ttl_days"
                            value="${esc(draft.max_key_ttl_days)}">
                    </div>
                    <div class="ges-gw-field">
                        <label class="ges-gw-check" for="ges-gw-policy-block-secrets">
                            <input id="ges-gw-policy-block-secrets" type="checkbox" data-form-field="block_secrets" ${draft.block_secrets ? 'checked' : ''}>
                            ${esc(tr('policy.blockSecrets'))}
                        </label>
                    </div>
                    <div class="ges-gw-field">
                        <label class="ges-gw-check" for="ges-gw-policy-block-db-passwords">
                            <input id="ges-gw-policy-block-db-passwords" type="checkbox" data-form-field="block_db_passwords" ${draft.block_db_passwords ? 'checked' : ''}>
                            ${esc(tr('policy.blockDbPasswords'))}
                        </label>
                    </div>
                    <div class="ges-gw-field">
                        <label class="ges-gw-check" for="ges-gw-policy-block-jwt">
                            <input id="ges-gw-policy-block-jwt" type="checkbox" data-form-field="block_jwt_tokens" ${draft.block_jwt_tokens ? 'checked' : ''}>
                            ${esc(tr('policy.blockJwt'))}
                        </label>
                    </div>
                    <div class="ges-gw-field ges-gw-field-full">
                        <label for="ges-gw-policy-custom-dlp">${esc(tr('policy.customDlp'))}</label>
                        <textarea class="ges-gw-textarea" id="ges-gw-policy-custom-dlp" rows="4" data-form-field="custom_dlp_patterns" spellcheck="false">${esc(draft.custom_dlp_patterns)}</textarea>
                        <span class="ges-gw-hint">${esc(tr('policy.customDlpHint'))}</span>
                    </div>
                </div>
                <div class="ges-gw-hint">${esc(tr('policy.unlimitedHint'))}</div>
                <div class="ges-gw-form-actions">
                    <button type="submit" class="ges-gw-btn ges-gw-btn-primary" id="ges-gw-policy-submit" ${isBusy('save-policy') ? 'disabled' : ''}>
                        <i class="fa-solid fa-floppy-disk" aria-hidden="true"></i> ${esc(tr('common.save'))}
                    </button>
                </div>
            </form>
        </div>
    `;
}

function renderSmartContextCard() {
    const draft = state.settingsDraft;
    const stats = state.smartContextStats || emptySmartContextStats();
    const profile = normalizeSmartContextProfile(draft.smart_context_profile);
    const locked = (field) => isFieldLocked(field);
    const lockInfo = (field) => lockBadgeHtml(field);

    const profileLocked = locked('smart_context_profile');
    const targetLocked = locked('smart_context_target_tokens');
    const autoEnrichLocked = locked('smart_context_auto_enrich');
    const enrichMaxLocked = locked('smart_context_enrich_max_tokens');
    const allScLocked = profileLocked && targetLocked && autoEnrichLocked && enrichMaxLocked;

    const isCustomProfile = profile === 'custom';
    const presetBudget = SMART_CONTEXT_PROFILE_PRESETS[profile];
    const targetDisplayValue = isCustomProfile
        ? asString(draft.smart_context_target_tokens, String(SMART_CONTEXT_DEFAULT_TARGET_TOKENS))
        : String(presetBudget || SMART_CONTEXT_DEFAULT_TARGET_TOKENS);
    const targetDisabled = (!isCustomProfile || targetLocked) ? 'disabled' : '';
    const autoEnrichEnabled = Boolean(draft.smart_context_auto_enrich);
    const enrichMaxDisabled = (!autoEnrichEnabled || enrichMaxLocked) ? 'disabled' : '';

    let targetHintKey = 'settings.scTargetHintOff';
    let statusBadgeClass = 'ges-gw-badge';
    let statusBadgeText = tr('settings.scBadgeOff');
    if (profile === 'weak_local') {
        targetHintKey = 'settings.scTargetHintWeakLocal';
        statusBadgeClass = 'ges-gw-badge ges-gw-badge-ok';
        statusBadgeText = tr('settings.scBadgeWeakLocal');
    } else if (profile === 'balanced') {
        targetHintKey = 'settings.scTargetHintBalanced';
        statusBadgeClass = 'ges-gw-badge ges-gw-badge-info';
        statusBadgeText = tr('settings.scBadgeBalanced');
    } else if (profile === 'custom') {
        targetHintKey = 'settings.scTargetHintCustom';
        statusBadgeClass = 'ges-gw-badge ges-gw-badge-info';
        const customNum = Number(draft.smart_context_target_tokens);
        const tokenLabel = Number.isFinite(customNum) && customNum > 0
            ? formatCompactCount(customNum)
            : asString(draft.smart_context_target_tokens, String(SMART_CONTEXT_DEFAULT_TARGET_TOKENS));
        statusBadgeText = tr('settings.scBadgeCustom', { tokens: tokenLabel });
    }

    const windowDays = stats.window_days || 7;
    const avgPctFormatted = `${Number(stats.avg_saved_pct || 0).toFixed(1)}%`;
    const cacheHitPctFormatted = `${Number(stats.avg_cache_hit_pct || 0).toFixed(1)}%`;
    const cachedTokensFormatted = formatCompactCount(stats.cached_tokens_total);
    const kpiItems = [
        {
            key: 'avg_saved_pct',
            label: tr('settings.scKpiAvgSaved'),
            value: avgPctFormatted,
            title: avgPctFormatted,
            accent: Number(stats.avg_saved_pct || 0) > 0,
            sub: ''
        },
        {
            key: 'avg_cache_hit_pct',
            label: tr('settings.scKpiCacheHit'),
            value: cacheHitPctFormatted,
            title: `${cacheHitPctFormatted} (${stats.cached_tokens_total} / ${stats.prompt_tokens_total})`,
            accent: Number(stats.avg_cache_hit_pct || 0) > 0,
            sub: tr('settings.scKpiCachedSub', { tokens: cachedTokensFormatted })
        },
        {
            key: 'tokens_saved_total',
            label: tr('settings.scKpiTokensSaved', { days: windowDays }),
            value: formatCompactCount(stats.tokens_saved_total),
            title: String(stats.tokens_saved_total),
            accent: Number(stats.tokens_saved_total || 0) > 0,
            sub: ''
        },
        {
            key: 'distilled_requests',
            label: tr('settings.scKpiDistilled'),
            value: formatCompactCount(stats.distilled_requests),
            title: String(stats.distilled_requests),
            accent: false,
            sub: stats.total_requests > 0
                ? tr('settings.scKpiOfTotal', { total: formatCompactCount(stats.total_requests) })
                : ''
        },
        {
            key: 'deduped_tools_total',
            label: tr('settings.scKpiDeduped'),
            value: formatCompactCount(stats.deduped_tools_total),
            title: String(stats.deduped_tools_total),
            accent: false,
            sub: ''
        },
        {
            key: 'enriched_requests',
            label: tr('settings.scKpiEnriched'),
            value: formatCompactCount(stats.enriched_requests),
            title: String(stats.enriched_requests),
            accent: false,
            sub: ''
        }
    ];

    return `
        <form id="ges-gw-smart-context-form" class="ges-gw-card ges-gw-form ges-gw-sc-card" data-form="smart-context">
            <div class="ges-gw-card-head">
                <div>
                    <h3>${esc(tr('settings.scTitle'))}</h3>
                    <div class="ges-gw-hint">${esc(tr('settings.scSubtitle'))}</div>
                </div>
                <span class="${esc(statusBadgeClass)}" id="ges-gw-sc-status-badge">${esc(statusBadgeText)}</span>
            </div>

            ${renderAlert(state.formErrors.smartContext, 'err')}

            <div class="ges-gw-sc-kpi-wrap" id="ges-gw-sc-kpi-strip" aria-label="${esc(tr('settings.scStatsTitle', { days: windowDays }))}">
                <div class="ges-gw-sc-kpi-head">
                    <div class="ges-gw-sc-kpi-label">${esc(tr('settings.scStatsTitle', { days: windowDays }))}</div>
                    <a href="/app/admin/audit?tab=usage" class="ges-gw-sc-audit-link" id="ges-gw-sc-audit-link"
                        data-route="/app/admin/audit?tab=usage" data-route-link data-action="open-audit-usage">
                        ${esc(tr('settings.scViewByProjectUser'))}
                    </a>
                </div>
                <div class="ges-gw-sc-kpi-grid">
                    ${kpiItems.map((item) => `
                        <div class="ges-gw-sc-kpi" data-sc-kpi="${esc(item.key)}" title="${esc(item.title)}">
                            <span class="ges-gw-sc-kpi-name">${esc(item.label)}</span>
                            <b class="ges-gw-sc-kpi-val${item.accent ? ' is-accent' : ''}">${esc(item.value)}</b>
                            ${item.sub ? `<span class="ges-gw-sc-kpi-sub">${esc(item.sub)}</span>` : ''}
                        </div>
                    `).join('')}
                </div>
            </div>

            <div class="ges-gw-form-grid">
                <div class="ges-gw-field ges-gw-field-full">
                    <label for="ges-gw-sc-profile">${esc(tr('settings.scProfile'))}${lockInfo('smart_context_profile')}</label>
                    <select class="ges-gw-select" id="ges-gw-sc-profile" data-form-field="smart_context_profile"
                        ${profileLocked ? 'disabled' : ''} title="${esc(profileLocked ? tr('settings.lockedByEnv') : '')}">
                        <option value="off"${profile === 'off' ? ' selected' : ''}>${esc(tr('settings.scProfileOff'))}</option>
                        <option value="weak_local"${profile === 'weak_local' ? ' selected' : ''}>${esc(tr('settings.scProfileWeakLocal'))}</option>
                        <option value="balanced"${profile === 'balanced' ? ' selected' : ''}>${esc(tr('settings.scProfileBalanced'))}</option>
                        <option value="custom"${profile === 'custom' ? ' selected' : ''}>${esc(tr('settings.scProfileCustom'))}</option>
                    </select>
                </div>

                <div class="ges-gw-field">
                    <label for="ges-gw-sc-target-tokens">${esc(tr('settings.scTargetTokens'))}${lockInfo('smart_context_target_tokens')}</label>
                    <input class="ges-gw-input" id="ges-gw-sc-target-tokens" type="number"
                        min="${SMART_CONTEXT_MIN_TARGET_TOKENS}" max="${SMART_CONTEXT_MAX_TARGET_TOKENS}" step="500"
                        data-form-field="smart_context_target_tokens"
                        value="${esc(targetDisplayValue)}" ${targetDisabled}
                        title="${esc(targetLocked ? tr('settings.lockedByEnv') : '')}">
                    <div class="ges-gw-hint">${esc(tr(targetHintKey))}</div>
                </div>

                <div class="ges-gw-field">
                    <label for="ges-gw-sc-enrich-max-tokens">${esc(tr('settings.scEnrichMaxTokens'))}${lockInfo('smart_context_enrich_max_tokens')}</label>
                    <input class="ges-gw-input" id="ges-gw-sc-enrich-max-tokens" type="number"
                        min="${SMART_CONTEXT_MIN_ENRICH_TOKENS}" max="${SMART_CONTEXT_MAX_ENRICH_TOKENS}" step="50"
                        data-form-field="smart_context_enrich_max_tokens"
                        value="${esc(draft.smart_context_enrich_max_tokens)}" ${enrichMaxDisabled}
                        title="${esc(enrichMaxLocked ? tr('settings.lockedByEnv') : '')}">
                    <div class="ges-gw-hint">${esc(autoEnrichEnabled ? tr('settings.scEnrichMaxHintOn') : tr('settings.scEnrichMaxHintOff'))}</div>
                </div>

                <div class="ges-gw-field ges-gw-field-full ges-gw-sc-check-wrap">
                    <label class="ges-gw-check" for="ges-gw-sc-auto-enrich">
                        <input id="ges-gw-sc-auto-enrich" type="checkbox" data-form-field="smart_context_auto_enrich"
                            ${autoEnrichEnabled ? 'checked' : ''} ${autoEnrichLocked ? 'disabled' : ''}
                            title="${esc(autoEnrichLocked ? tr('settings.lockedByEnv') : '')}">
                        <span>${esc(tr('settings.scAutoEnrich'))}</span>${lockInfo('smart_context_auto_enrich')}
                    </label>
                    <div class="ges-gw-hint">${esc(tr('settings.scAutoEnrichHint'))}</div>
                </div>
            </div>

            <div class="ges-gw-form-actions">
                <button type="submit" class="ges-gw-btn ges-gw-btn-primary" id="ges-gw-smart-context-submit"
                    ${(isBusy('save-smart-context') || allScLocked) ? 'disabled' : ''}>
                    <i class="fa-solid fa-floppy-disk" aria-hidden="true"></i> ${esc(tr('settings.scSave'))}
                </button>
                ${allScLocked ? `<span class="ges-gw-hint">${esc(tr('settings.scAllLocked'))}</span>` : ''}
            </div>
        </form>
    `;
}

function renderSettingsPanel() {
    const draft = state.settingsDraft;
    const settings = state.settings || {};
    const localOnly = toBool(settings.local_only, false) || isFieldLocked('odc_local_only');
    const locked = (field) => isFieldLocked(field);
    const disabledAttr = (field) => (locked(field) ? 'disabled' : '');
    const lockInfo = (field) => lockBadgeHtml(field);
    const auditDisabled = disabledAttr('audit_mode');
    const previewDisabled = disabledAttr('audit_preview_chars');
    const retentionDisabled = disabledAttr('audit_retention_days');
    const blockSecretsDisabled = disabledAttr('block_secrets');
    const deviceFlowDisabled = disabledAttr('allow_device_flow');
    const accessTtlDisabled = disabledAttr('access_token_ttl_seconds');
    const refreshTtlDisabled = disabledAttr('refresh_token_ttl_seconds');
    const defaultConcurrentDisabled = disabledAttr('default_max_concurrent_per_user');
    const defaultQueuedDisabled = disabledAttr('default_max_queued_per_user');
    const defaultIntervalDisabled = disabledAttr('default_min_request_interval_ms');
    const hostsList = Array.isArray(settings.allowed_upstream_hosts)
        ? settings.allowed_upstream_hosts.join(', ')
        : asString(settings.allowed_upstream_hosts || '');
    const attrBool = (field) => (locked(field) ? ' disabled' : '');

    return `
        <div class="ges-gw-panel ${state.activePanel === 'settings' ? 'is-active' : ''}" id="${PANEL_IDS.settings}" role="tabpanel" aria-labelledby="${TAB_IDS.settings}">
            ${renderAlert(state.errors.settings, 'err')}
            ${renderAlert(state.formErrors.settings, 'err')}
            <div class="ges-gw-card ${localOnly ? 'ges-gw-odc-card' : ''}">
                <div class="ges-gw-odc-row">
                    <div>
                        <h3>${esc(tr('settings.odcTitle'))}</h3>
                        <div class="ges-gw-hint">${esc(localOnly ? tr('settings.odcLockedHelp') : tr('settings.odcUnlockedHelp'))}</div>
                    </div>
                    ${localOnly
                        ? `<span class="ges-gw-badge ges-gw-badge-warn" id="ges-gw-odc-lock-badge"><i class="fa-solid fa-lock" aria-hidden="true"></i> ${esc(tr('settings.odcLocked'))}</span>`
                        : `<span class="ges-gw-badge ges-gw-badge-ok" id="ges-gw-odc-lock-badge"><i class="fa-solid fa-lock-open" aria-hidden="true"></i> ${esc(tr('settings.odcUnlocked'))}</span>`}
                </div>
            </div>

            ${renderSmartContextCard()}

            <form id="ges-gw-settings-form" class="ges-gw-card ges-gw-form" data-form="settings">
                <div class="ges-gw-card-head">
                    <div>
                        <h3>${esc(tr('settings.title'))}</h3>
                        <div class="ges-gw-hint">${esc(tr('settings.subtitle'))}</div>
                    </div>
                </div>
                <div class="ges-gw-form-grid">
                    <div class="ges-gw-field">
                        <label for="ges-gw-settings-audit-mode">${esc(tr('settings.auditMode'))}${lockInfo('audit_mode')}</label>
                        <select class="ges-gw-select" id="ges-gw-settings-audit-mode" data-form-field="audit_mode" ${auditDisabled} title="${esc(locked('audit_mode') ? tr('settings.lockedByEnv') : '')}">
                            <option value="metadata_only"${draft.audit_mode === 'metadata_only' ? ' selected' : ''}>${esc(tr('settings.metadataOnly'))}</option>
                            <option value="masked_preview"${draft.audit_mode === 'masked_preview' ? ' selected' : ''}>${esc(tr('settings.maskedPreview'))}</option>
                        </select>
                    </div>
                    <div class="ges-gw-field">
                        <label for="ges-gw-settings-preview-chars">${esc(tr('settings.auditPreviewChars'))}${lockInfo('audit_preview_chars')}</label>
                        <input class="ges-gw-input" id="ges-gw-settings-preview-chars" type="number" min="0" max="16384" data-form-field="audit_preview_chars"
                            value="${esc(draft.audit_preview_chars)}" ${previewDisabled}>
                    </div>
                    <div class="ges-gw-field">
                        <label for="ges-gw-settings-retention-days">${esc(tr('settings.auditRetentionDays'))}${lockInfo('audit_retention_days')}</label>
                        <input class="ges-gw-input" id="ges-gw-settings-retention-days" type="number" min="1" max="3650" data-form-field="audit_retention_days"
                            value="${esc(draft.audit_retention_days)}" ${retentionDisabled}>
                    </div>
                    <div class="ges-gw-field">
                        <label for="ges-gw-settings-access-ttl">${esc(tr('settings.accessTtl'))}${lockInfo('access_token_ttl_seconds')}</label>
                        <input class="ges-gw-input" id="ges-gw-settings-access-ttl" type="number" min="1" data-form-field="access_token_ttl_seconds"
                            value="${esc(draft.access_token_ttl_seconds)}" ${accessTtlDisabled}>
                    </div>
                    <div class="ges-gw-field">
                        <label for="ges-gw-settings-refresh-ttl">${esc(tr('settings.refreshTtl'))}${lockInfo('refresh_token_ttl_seconds')}</label>
                        <input class="ges-gw-input" id="ges-gw-settings-refresh-ttl" type="number" min="1" data-form-field="refresh_token_ttl_seconds"
                            value="${esc(draft.refresh_token_ttl_seconds)}" ${refreshTtlDisabled}>
                    </div>
                    <div class="ges-gw-field">
                        <label for="ges-gw-settings-default-concurrent">${esc(tr('settings.defaultPerUserConcurrent'))}${lockInfo('default_max_concurrent_per_user')}</label>
                        <input class="ges-gw-input" id="ges-gw-settings-default-concurrent" type="number" min="1" max="32" data-form-field="default_max_concurrent_per_user"
                            value="${esc(draft.default_max_concurrent_per_user)}" ${defaultConcurrentDisabled}>
                    </div>
                    <div class="ges-gw-field">
                        <label for="ges-gw-settings-default-queued">${esc(tr('settings.defaultPerUserQueue'))}${lockInfo('default_max_queued_per_user')}</label>
                        <input class="ges-gw-input" id="ges-gw-settings-default-queued" type="number" min="0" max="100" data-form-field="default_max_queued_per_user"
                            value="${esc(draft.default_max_queued_per_user)}" ${defaultQueuedDisabled}>
                    </div>
                    <div class="ges-gw-field">
                        <label for="ges-gw-settings-default-interval">${esc(tr('settings.defaultMinInterval'))}${lockInfo('default_min_request_interval_ms')}</label>
                        <input class="ges-gw-input" id="ges-gw-settings-default-interval" type="number" min="0" max="60000" data-form-field="default_min_request_interval_ms"
                            value="${esc(draft.default_min_request_interval_ms)}" ${defaultIntervalDisabled}>
                    </div>
                    <div class="ges-gw-field">
                        <label class="ges-gw-check" for="ges-gw-settings-block-secrets">
                            <input id="ges-gw-settings-block-secrets" type="checkbox" data-form-field="block_secrets" ${draft.block_secrets ? 'checked' : ''} ${blockSecretsDisabled}>
                            ${esc(tr('settings.blockSecrets'))}${lockInfo('block_secrets')}
                        </label>
                    </div>
                    <div class="ges-gw-field">
                        <label class="ges-gw-check" for="ges-gw-settings-allow-device-flow">
                            <input id="ges-gw-settings-allow-device-flow" type="checkbox" data-form-field="allow_device_flow" ${draft.allow_device_flow ? 'checked' : ''} ${deviceFlowDisabled}>
                            ${esc(tr('settings.allowDeviceFlow'))}${lockInfo('allow_device_flow')}
                        </label>
                    </div>
                </div>
                <div class="ges-gw-form-actions">
                    <button type="submit" class="ges-gw-btn ges-gw-btn-primary" id="ges-gw-settings-submit" ${isBusy('save-settings') ? 'disabled' : ''}>
                        <i class="fa-solid fa-floppy-disk" aria-hidden="true"></i> ${esc(tr('common.save'))}
                    </button>
                </div>
            </form>

            <div class="ges-gw-card">
                <div class="ges-gw-card-head">
                    <h3>${esc(tr('settings.readOnlyInfo'))}</h3>
                </div>
                <div class="ges-gw-kv-grid">
                    <div class="ges-gw-kv">
                        <span>${esc(tr('settings.publicBaseUrl'))}</span>
                        <b>${esc(asString(settings.public_base_url, '—') || '—')}</b>
                    </div>
                    <div class="ges-gw-kv">
                        <span>${esc(tr('settings.publicGatewayUrl'))}</span>
                        <b>${esc(asString(settings.public_gateway_url, '—') || '—')}</b>
                    </div>
                    <div class="ges-gw-kv">
                        <span>${esc(tr('settings.allowedHosts'))}</span>
                        <b>${esc(hostsList || tr('common.none'))}</b>
                    </div>
                    <div class="ges-gw-kv">
                        <span>${esc(tr('settings.allowRegistration'))}</span>
                        <b>${esc(toBool(settings.allow_registration, false) ? tr('common.yes') : tr('common.no'))}</b>
                    </div>
                    <div class="ges-gw-kv">
                        <span>${esc(tr('settings.requireRestAuth'))}</span>
                        <b>${esc(toBool(settings.require_rest_auth, false) ? tr('common.yes') : tr('common.no'))}</b>
                    </div>
                    <div class="ges-gw-kv">
                        <span>${esc(tr('settings.odcTitle'))}</span>
                        <b>${esc(localOnly ? tr('settings.odcLocked') : tr('settings.odcUnlocked'))}</b>
                    </div>
                </div>
            </div>
        </div>
    `;
}

function normalizePermGroup(rawGroup, capId) {
    const raw = String(rawGroup || '').trim();
    if (raw) {
        const canonical = PERM_GROUP_ORDER.find(g => g.toLowerCase() === raw.toLowerCase());
        if (canonical) return canonical;
        const lower = raw.toLowerCase();
        if (lower.includes('knowledge') || lower.includes('doc')) return 'Knowledge & Docs';
        if (lower.includes('download') || lower.includes('export')) return 'Download & Export';
        if (lower.includes('pm') || lower.includes('ba') || lower.includes('qc')) return 'PM/BA/QC';
        if (lower.includes('code') || lower.includes('mcp')) return 'Code & MCP';
        if (lower.includes('llm') || lower.includes('gateway')) return 'LLM Gateway';
        if (lower.includes('team') || lower.includes('iam')) return 'Team & IAM';
        if (lower.includes('audit') || lower.includes('security')) return 'Audit & Security';
        return raw;
    }
    const prefix = String(capId || '').split(':')[0].trim().toLowerCase();
    return PERM_GROUP_FALLBACK[prefix] || 'Other';
}

function normalizeCatalogItem(item) {
    if (typeof item === 'string') {
        const id = item.trim();
        if (!id) return null;
        return {
            id,
            group: normalizePermGroup('', id),
            label: id,
            description: '',
            admin_only: false
        };
    }
    if (!item || typeof item !== 'object') return null;
    const id = asString(item.id ?? item.capability ?? item.key ?? item.name ?? item.value).trim();
    if (!id) return null;
    return {
        id,
        group: normalizePermGroup(
            item.group ?? item.category ?? item.section ?? item.group_label ?? '',
            id
        ),
        label: asString(item.label ?? item.title ?? item.name ?? id) || id,
        description: asString(item.description ?? item.help ?? item.hint ?? ''),
        admin_only: toBool(item.admin_only ?? item.adminOnly, false)
    };
}

function normalizePermissionCatalog(raw) {
    let list = [];
    if (Array.isArray(raw)) {
        list = raw;
    } else if (raw && typeof raw === 'object') {
        list = Object.entries(raw).map(([key, value]) => {
            if (value && typeof value === 'object' && !Array.isArray(value)) {
                return { id: key, ...value };
            }
            return { id: key };
        });
    }
    const seen = new Set();
    const out = [];
    list.forEach((item) => {
        const normalized = normalizeCatalogItem(item);
        if (!normalized || seen.has(normalized.id)) return;
        seen.add(normalized.id);
        out.push(normalized);
    });
    return out;
}

function buildCatalogWithExtras(extraIds) {
    const catalog = normalizePermissionCatalog(state.permissionCatalog);
    const seen = new Set(catalog.map(item => item.id));
    (Array.isArray(extraIds) ? extraIds : []).forEach((rawId) => {
        const id = String(rawId || '').trim();
        if (!id || seen.has(id)) return;
        seen.add(id);
        catalog.push({
            id,
            group: normalizePermGroup('', id),
            label: id,
            description: '',
            admin_only: false
        });
    });
    return catalog;
}

function groupPermissions(catalog) {
    const map = new Map();
    (Array.isArray(catalog) ? catalog : []).forEach((item) => {
        const group = item.group || 'Other';
        if (!map.has(group)) map.set(group, []);
        map.get(group).push(item);
    });
    const rank = (group) => {
        const idx = PERM_GROUP_ORDER.findIndex(g => g.toLowerCase() === String(group).toLowerCase());
        return idx === -1 ? PERM_GROUP_ORDER.length : idx;
    };
    return Array.from(map.entries())
        .sort((a, b) => rank(a[0]) - rank(b[0]) || a[0].localeCompare(b[0]))
        .map(([group, items]) => ({ group, items }));
}

function stringList(value) {
    if (Array.isArray(value)) {
        return value.map(item => String(item || '').trim()).filter(Boolean);
    }
    if (typeof value === 'string' && value.trim()) {
        try {
            const parsed = JSON.parse(value);
            if (Array.isArray(parsed)) return parsed.map(item => String(item || '').trim()).filter(Boolean);
        } catch (_) {
            return value.split(/[,\n]/).map(item => item.trim()).filter(Boolean);
        }
    }
    return [];
}

function uniqueStrings(list) {
    const seen = new Set();
    const out = [];
    (Array.isArray(list) ? list : []).forEach((item) => {
        const s = String(item || '').trim();
        if (!s || seen.has(s)) return;
        seen.add(s);
        out.push(s);
    });
    return out;
}

function parseMcpList(value) {
    if (Array.isArray(value)) return uniqueStrings(value);
    if (typeof value === 'string' && value.trim()) {
        const raw = value.trim();
        if (raw.startsWith('[')) {
            try {
                const parsed = JSON.parse(raw);
                if (Array.isArray(parsed)) return uniqueStrings(parsed);
            } catch (_) {
                // Fall through to CSV parsing.
            }
        }
        return uniqueStrings(raw.split(/[,\n]/));
    }
    return [];
}

function normalizeMcpAccess(value) {
    const s = String(value || '').trim().toLowerCase();
    if (s === 'write' || s === 'admin' || s === 'read') return s;
    return 'read';
}

function mcpAccessBadgeHtml(access) {
    const kind = normalizeMcpAccess(access);
    const key = kind === 'write'
        ? 'roles.mcpAccessWrite'
        : (kind === 'admin' ? 'roles.mcpAccessAdmin' : 'roles.mcpAccessRead');
    return `<span class="ges-mcp-badge-${kind}">${esc(tr(key))}</span>`;
}

function normalizeMcpToolCatalog(raw) {
    let list = [];
    if (Array.isArray(raw)) {
        list = raw;
    } else if (raw && typeof raw === 'object') {
        list = Object.entries(raw).map(([key, value]) => (
            value && typeof value === 'object' && !Array.isArray(value)
                ? { id: key, ...value }
                : { id: key, label: String(value || key) }
        ));
    }
    const seen = new Set();
    const out = [];
    list.forEach((item) => {
        if (typeof item === 'string') {
            const id = item.trim();
            if (!id || seen.has(id)) return;
            seen.add(id);
            out.push({ id, group: 'MCP Tools', label: id, description: '', access: 'read', admin_only: false });
            return;
        }
        if (!item || typeof item !== 'object') return;
        const id = asString(item.id ?? item.tool ?? item.name ?? item.value).trim();
        if (!id || seen.has(id)) return;
        seen.add(id);
        out.push({
            id,
            group: asString(item.group ?? item.category ?? 'MCP Tools').trim() || 'MCP Tools',
            label: asString(item.label ?? item.title ?? item.name ?? id).trim() || id,
            description: asString(item.description ?? item.help ?? item.hint ?? ''),
            access: normalizeMcpAccess(item.access ?? item.permission ?? item.mode ?? item.kind),
            admin_only: toBool(item.admin_only ?? item.adminOnly, false)
        });
    });
    return out;
}

function normalizeMcpToolGroups(raw) {
    const list = Array.isArray(raw)
        ? raw
        : (raw && typeof raw === 'object'
            ? Object.entries(raw).map(([key, value]) => (
                value && typeof value === 'object' && !Array.isArray(value)
                    ? { id: key, ...value }
                    : { id: key, label: String(value || key) }
            ))
            : []);
    const seen = new Set();
    const out = [];
    list.forEach((item) => {
        if (typeof item === 'string') {
            const id = item.trim();
            if (!id || seen.has(id)) return;
            seen.add(id);
            out.push({ id, label: id });
            return;
        }
        if (!item || typeof item !== 'object') return;
        const id = asString(item.id ?? item.group ?? item.key ?? item.value).trim();
        if (!id || seen.has(id)) return;
        seen.add(id);
        out.push({ id, label: asString(item.label ?? item.title ?? item.name ?? id).trim() || id });
    });
    return out;
}

function mcpToolGroupsWithItems(catalog, groups) {
    const groupDefs = normalizeMcpToolGroups(groups);
    const labelMap = new Map(groupDefs.map(g => [g.id, g.label]));
    const map = new Map();
    (Array.isArray(catalog) ? catalog : []).forEach((item) => {
        const gid = item.group || 'MCP Tools';
        if (!map.has(gid)) map.set(gid, []);
        map.get(gid).push(item);
    });
    const orderedIds = [];
    groupDefs.forEach((g) => {
        if (map.has(g.id) && !orderedIds.includes(g.id)) orderedIds.push(g.id);
    });
    Array.from(map.keys()).forEach((gid) => {
        if (!orderedIds.includes(gid)) orderedIds.push(gid);
    });
    return orderedIds.map(gid => ({
        id: gid,
        label: localizeBilingualLabel(labelMap.get(gid) || gid),
        items: map.get(gid) || []
    }));
}

function mcpScopeFromTools(rawList) {
    const items = uniqueStrings(parseMcpList(rawList));
    if (items.includes('*')) return { mode: 'all', selected: [] };
    const filtered = items.filter(id => id !== '__none__' && id !== '*');
    return { mode: filtered.length ? 'custom' : 'none', selected: filtered };
}

function roleMcpScopeFromRaw(mcpToolsRaw, allowedToolsRaw) {
    const rawList = parseMcpList(mcpToolsRaw);
    const allowedStr = allowedToolsRaw === null || allowedToolsRaw === undefined
        ? ''
        : String(allowedToolsRaw).trim();
    if (rawList.includes('*') || allowedStr === '*') {
        return { mode: 'all', selected: [] };
    }
    if (allowedStr === '__none__') {
        return { mode: 'none', selected: [] };
    }
    const allowedList = allowedStr && allowedStr !== '*' && allowedStr !== '__none__'
        ? parseMcpList(allowedStr)
        : [];
    const explicit = uniqueStrings([
        ...rawList.filter(id => id !== '*' && id !== '__none__'),
        ...allowedList
    ]);
    if (explicit.length) return { mode: 'custom', selected: explicit };
    return { mode: 'none', selected: [] };
}

function adminMcpAllIds(extraLists = []) {
    const ids = uniqueStrings((state.mcpToolCatalog || []).map(item => item.id));
    (extraLists || []).forEach(list => {
        parseMcpList(list).forEach((id) => {
            if (id && id !== '*' && id !== '__none__' && !ids.includes(id)) ids.push(id);
        });
    });
    return ids;
}

function mcpResolvedSet(mode, selected, allIds) {
    if (mode === 'all') return new Set(allIds || []);
    if (mode === 'none') return new Set();
    return new Set(uniqueStrings(selected).filter(id => id !== '*' && id !== '__none__'));
}

function computeMcpDiff(defaultMode, defaultSelected, effectiveMode, effectiveSelected, catalogIds) {
    const allIds = uniqueStrings([
        ...(Array.isArray(catalogIds) ? catalogIds : []),
        ...(defaultMode === 'custom' ? uniqueStrings(defaultSelected) : []),
        ...(effectiveMode === 'custom' ? uniqueStrings(effectiveSelected) : [])
    ]);
    const defaults = mcpResolvedSet(defaultMode, defaultSelected, allIds);
    const effective = mcpResolvedSet(effectiveMode, effectiveSelected, allIds);
    return {
        added: Array.from(effective).filter(id => !defaults.has(id)),
        removed: Array.from(defaults).filter(id => !effective.has(id))
    };
}

function mcpPayloadList(mode, selected) {
    if (mode === 'all') return ['*'];
    if (mode === 'none') return [];
    return uniqueStrings(selected).filter(id => id !== '*' && id !== '__none__');
}

function mcpPayloadAllowed(mode, selected) {
    if (mode === 'all') return '*';
    const list = mcpPayloadList('custom', selected);
    return list.length ? list.join(',') : '__none__';
}

function buildMcpCatalogWithExtras(extraIds) {
    const catalog = (state.mcpToolCatalog || []).slice();
    const seen = new Set(catalog.map(item => item.id));
    parseMcpList(extraIds).forEach((id) => {
        if (!id || id === '*' || id === '__none__' || seen.has(id)) return;
        seen.add(id);
        catalog.push({
            id,
            group: 'MCP Tools',
            label: id,
            description: '',
            access: 'read',
            admin_only: false
        });
    });
    return catalog;
}

function normalizeUserPermissionsPayload(data, username) {
    const src = data && typeof data === 'object' ? data : {};
    const responseCatalogRaw = src.permission_catalog ?? src.catalog ?? src.permissions_catalog ?? src.available_permissions;
    if (Array.isArray(responseCatalogRaw)) {
        const normalizedCatalog = normalizePermissionCatalog(responseCatalogRaw);
        if (normalizedCatalog.length) state.permissionCatalog = normalizedCatalog;
    }
    const pickList = (keys) => {
        for (const key of keys) {
            if (Array.isArray(src[key])) return stringList(src[key]);
        }
        return null;
    };
    const roleDefault = pickList([
        'role_default_capabilities',
        'default_capabilities',
        'role_capabilities',
        'default_permissions',
        'role_permissions',
        'role_default',
        'defaults'
    ]) || [];
    const effective = pickList([
        'effective_capabilities',
        'capabilities',
        'permissions',
        'granted_capabilities',
        'effective_permissions'
    ]) || [];
    const rolePreset = asString(src.role_preset ?? src.role ?? src.preset ?? '');
    const effectiveSet = new Set(effective);
    const defaultSet = new Set(roleDefault);
    const addedRaw = pickList(['added_capabilities', 'added', 'added_permissions']);
    const removedRaw = pickList(['removed_capabilities', 'removed', 'removed_permissions']);
    const added = addedRaw || effective.filter(id => !defaultSet.has(id));
    const removed = removedRaw || roleDefault.filter(id => !effectiveSet.has(id));
    const computedCustomized = added.length > 0 || removed.length > 0;
    let customized;
    if (src.customized !== undefined) {
        customized = toBool(src.customized, computedCustomized);
    } else if (
        'added_capabilities' in src
        || 'removed_capabilities' in src
        || 'default_capabilities' in src
        || 'role_default_capabilities' in src
    ) {
        customized = computedCustomized;
    } else {
        customized = toBool(src.is_customized, computedCustomized);
    }

    const mcpDefaultRaw = pickList(['default_mcp_tools', 'role_default_mcp_tools', 'mcp_role_default']);
    const mcpEffectiveRaw = pickList(['effective_mcp_tools', 'mcp_tools', 'allowed_mcp_tools']);
    const allowedToolsRaw = asString(src.allowed_tools ?? '');
    const roleMatch = (state.roles || []).find(role => (
        asString(role && (role.role_id ?? role.role_preset ?? role.id)).trim().toLowerCase() === rolePreset.trim().toLowerCase()
    ));
    const defaultScope = mcpDefaultRaw !== null
        ? mcpScopeFromTools(mcpDefaultRaw)
        : (roleMatch
            ? roleMcpScopeFromRaw(roleMatch.mcp_tools, roleMatch.allowed_tools)
            : { mode: 'none', selected: [] });
    const effectiveScope = mcpEffectiveRaw !== null
        ? mcpScopeFromTools(mcpEffectiveRaw)
        : (allowedToolsRaw
            ? roleMcpScopeFromRaw([], allowedToolsRaw)
            : { mode: defaultScope.mode, selected: defaultScope.selected.slice() });
    const allMcpIds = adminMcpAllIds([defaultScope.selected, effectiveScope.selected]);
    const computedMcpDiff = computeMcpDiff(
        defaultScope.mode,
        defaultScope.selected,
        effectiveScope.mode,
        effectiveScope.selected,
        allMcpIds
    );
    const addedMcpRaw = pickList(['added_mcp_tools', 'added_tools']);
    const removedMcpRaw = pickList(['removed_mcp_tools', 'removed_tools']);
    const mcpAdded = addedMcpRaw || computedMcpDiff.added;
    const mcpRemoved = removedMcpRaw || computedMcpDiff.removed;
    const mcpCustomizedRaw = src.is_mcp_customized ?? src.mcp_customized;
    const mcpCustomized = mcpCustomizedRaw === undefined || mcpCustomizedRaw === null
        ? (mcpAdded.length > 0 || mcpRemoved.length > 0)
        : toBool(mcpCustomizedRaw, mcpAdded.length > 0 || mcpRemoved.length > 0);

    return {
        username: asString(src.username ?? src.user ?? '', username) || username,
        loading: false,
        loaded: true,
        saving: false,
        resetting: false,
        error: '',
        rolePreset,
        roleDefault: roleDefault.length ? roleDefault : effective.slice(),
        effective,
        selected: effective.slice(),
        added,
        removed,
        customized,
        mcpDefault: mcpDefaultRaw !== null ? uniqueStrings(mcpDefaultRaw) : (defaultScope.mode === 'all' ? ['*'] : defaultScope.selected.slice()),
        mcpEffective: mcpEffectiveRaw !== null ? uniqueStrings(mcpEffectiveRaw) : (effectiveScope.mode === 'all' ? ['*'] : effectiveScope.selected.slice()),
        mcpDefaultMode: defaultScope.mode,
        mcpDefaultSelected: defaultScope.selected.slice(),
        mcpMode: effectiveScope.mode,
        mcpSelected: effectiveScope.selected.slice(),
        mcpAdded,
        mcpRemoved,
        mcpCustomized
    };
}

function roleQuotaValue(value) {
    if (value === null || value === undefined || value === '') return '—';
    return limitValueText(value);
}

function renderRoleCardHtml(role) {
    const r = role && typeof role === 'object' ? role : {};
    const roleId = asString(r.role_id ?? r.id);
    const displayName = asString(r.display_name, roleId) || roleId;
    const description = asString(r.description);
    const caps = stringList(r.capabilities);
    const isSystem = toBool(r.is_system, false);
    const creatableByPm = toBool(r.creatable_by_pm ?? r.pm_creatable, false);
    const llmEnabled = toBool(r.llm_enabled, true);
    const baseRole = asString(r.base_role, '—') || '—';
    const badgeClass = isSystem ? 'ges-badge-system' : 'ges-badge-custom';
    const badgeText = isSystem ? tr('roles.system') : tr('roles.custom');
    const capPreview = caps.slice(0, 10).map(cap => `<span class="ges-gw-badge">${esc(cap)}</span>`).join('');
    const moreCount = Math.max(0, caps.length - 10);
    const mcpScope = roleMcpScopeFromRaw(r.mcp_tools, r.allowed_tools);
    const mcpToolCount = mcpScope.mode === 'custom'
        ? mcpScope.selected.length
        : (mcpScope.mode === 'all' ? (state.mcpToolCatalog || []).length : 0);
    const mcpBadgeText = mcpScope.mode === 'all'
        ? tr('roles.mcpBadgeAll')
        : (mcpScope.mode === 'none' ? tr('roles.mcpBadgeNone') : tr('roles.mcpBadgeCount', { count: mcpToolCount }));
    const mcpBadgeClass = mcpScope.mode === 'all'
        ? 'ges-gw-badge-ok'
        : (mcpScope.mode === 'none' ? 'ges-gw-badge-danger' : 'ges-gw-badge-info');
    const mcpPreviewItems = mcpScope.mode === 'custom' ? mcpScope.selected.slice(0, 8) : [];
    const mcpMoreCount = Math.max(0, (mcpScope.mode === 'custom' ? mcpScope.selected.length : 0) - mcpPreviewItems.length);
    const mcpPreviewHtml = mcpPreviewItems.length
        ? `<div class="ges-gw-actions ges-mcp-preview">
                ${mcpPreviewItems.map(tool => `<span class="ges-gw-badge ges-mcp-preview-pill">${esc(tool)}</span>`).join('')}
                ${mcpMoreCount > 0 ? `<span class="ges-gw-badge">+${esc(String(mcpMoreCount))}</span>` : ''}
            </div>`
        : '';
    const quotas = [
        ['RPM', r.default_rpm_limit],
        ['TPM', r.default_tpm_limit],
        ['Daily tokens', r.default_daily_token_limit],
        ['Concurrent', r.default_max_concurrent],
        ['Queued', r.default_max_queued],
        ['Interval ms', r.default_min_interval_ms]
    ];
    return `
        <div class="ges-role-card" data-role-id="${esc(roleId)}">
            <div class="ges-role-card-head">
                <div>
                    <div class="ges-gw-item-title">${esc(displayName)}</div>
                    <div class="ges-gw-role-id">${esc(roleId)}</div>
                </div>
                <div class="ges-gw-role-meta">
                    <span class="${badgeClass}">${esc(badgeText)}</span>
                </div>
            </div>
            ${description ? `<div class="ges-gw-hint">${esc(description)}</div>` : ''}
            <div class="ges-gw-role-meta">
                <span class="ges-gw-badge">${esc(tr('roles.baseRole'))}: ${esc(baseRole)}</span>
                ${creatableByPm ? `<span class="ges-gw-badge ges-gw-badge-info">${esc(tr('roles.creatableByPm'))}</span>` : ''}
                <span class="ges-gw-badge ${llmEnabled ? 'ges-gw-badge-ok' : 'ges-gw-badge-warn'}">${esc(llmEnabled ? tr('roles.llmEnabled') : tr('roles.llmDisabled'))}</span>
                <span class="ges-gw-badge">${esc(tr('roles.permissionCount', { count: caps.length }))}</span>
                <span class="ges-gw-badge ${mcpBadgeClass}" data-role-badge-mcp="${esc(roleId)}">${esc(mcpBadgeText)}</span>
            </div>
            <div class="ges-gw-actions">
                ${capPreview || `<span class="ges-gw-hint">${esc(tr('common.none'))}</span>`}
                ${moreCount > 0 ? `<span class="ges-gw-badge">+${esc(String(moreCount))}</span>` : ''}
            </div>
            ${mcpPreviewHtml}
            <div>
                <div class="ges-gw-hint" style="margin-bottom:0.3rem;font-weight:600;">${esc(tr('roles.quotas'))}</div>
                <div class="ges-gw-role-quotas">
                    ${quotas.map(([label, value]) => `
                        <div class="ges-gw-quota-item">
                            <span>${esc(label)}</span>
                            <b>${esc(roleQuotaValue(value))}</b>
                        </div>
                    `).join('')}
                </div>
            </div>
            <div class="ges-gw-actions">
                <button type="button" class="ges-gw-btn ges-gw-btn-sm" data-action="edit-role" data-role-id="${esc(roleId)}">
                    <i class="fa-solid fa-pen" aria-hidden="true"></i> ${esc(tr('roles.edit'))}
                </button>
                ${!isSystem ? `
                    <button type="button" class="ges-gw-btn ges-gw-btn-sm ges-gw-btn-danger" data-action="delete-role" data-role-id="${esc(roleId)}">
                        <i class="fa-solid fa-trash" aria-hidden="true"></i> ${esc(tr('roles.delete'))}
                    </button>
                ` : ''}
            </div>
        </div>
    `;
}

function renderRoleEditorModalHtml() {
    const modal = state.roleModal;
    if (!modal) return '';
    const draft = modal.draft || emptyRoleDraft();
    const editing = modal.mode === 'edit';
    const baseRoles = uniqueStrings([
        ...BASE_ROLE_OPTIONS,
        ...state.roles.map(role => asString(role && role.base_role)).filter(Boolean),
        draft.base_role
    ]);
    const catalog = buildCatalogWithExtras(draft.capabilities);
    const groups = groupPermissions(catalog);
    const selectedSet = new Set(draft.capabilities || []);
    const permGrid = groups.map(({ group, items }) => `
        <div class="ges-perm-group">
            <div class="ges-gw-card-head">
                <h4>${esc(group)}</h4>
                <span class="ges-gw-count">${esc(String(items.length))}</span>
            </div>
            ${items.map((item) => `
                <label class="ges-perm-item">
                    <span class="ges-gw-perm-label">
                        <input type="checkbox" data-role="role-perm" data-perm-id="${esc(item.id)}" ${selectedSet.has(item.id) ? 'checked' : ''}>
                        <span class="ges-gw-perm-text">
                            <span>${esc(item.label || item.id)} ${item.admin_only ? `<span class="ges-gw-badge ges-gw-badge-warn">${esc(tr('roles.adminOnly'))}</span>` : ''}</span>
                            <span class="ges-gw-perm-id">${esc(item.id)}</span>
                            ${item.description ? `<span class="ges-gw-perm-desc">${esc(item.description)}</span>` : ''}
                        </span>
                    </span>
                </label>
            `).join('')}
        </div>
    `).join('');
    const mcpCatalog = buildMcpCatalogWithExtras(draft.mcp_tools);
    const mcpGroups = mcpToolGroupsWithItems(mcpCatalog, state.mcpToolGroups);
    const mcpScope = mcpScopeFromTools(draft.mcp_tools);
    const mcpMode = draft.mcp_mode || mcpScope.mode;
    const mcpAll = mcpMode === 'all';
    const customMcpSet = new Set(mcpMode === 'custom' ? parseMcpList(draft.mcp_tools) : []);
    const selectedMcpCount = mcpAll ? mcpCatalog.length : (mcpMode === 'custom' ? customMcpSet.size : 0);
    const mcpGrid = mcpGroups.map(({ label, items }) => `
        <div class="ges-perm-group">
            <div class="ges-gw-card-head">
                <h4>${esc(label)}</h4>
                <span class="ges-gw-count">${esc(String(items.length))}</span>
            </div>
            ${items.map((item) => `
                <label class="ges-perm-item ges-mcp-item" data-mcp-tool-item="${esc(item.id)}">
                    <span class="ges-gw-perm-label">
                        <input type="checkbox" data-role="role-mcp-tool" data-tool-id="${esc(item.id)}" ${(mcpAll || customMcpSet.has(item.id)) ? 'checked' : ''}>
                        <span class="ges-gw-perm-text">
                            <span class="ges-mcp-item-head">
                                <span>${esc(item.label || item.id)}</span>
                                ${mcpAccessBadgeHtml(item.access)}
                                ${item.admin_only ? `<span class="ges-gw-badge ges-gw-badge-warn">${esc(tr('roles.adminOnly'))}</span>` : ''}
                            </span>
                            <span class="ges-gw-perm-id">${esc(item.id)}</span>
                            ${item.description ? `<span class="ges-gw-perm-desc">${esc(item.description)}</span>` : ''}
                        </span>
                    </span>
                </label>
            `).join('')}
        </div>
    `).join('');
    return `
        <div class="ges-gw-modal-overlay" role="presentation">
            <div class="ges-gw-modal" role="dialog" aria-modal="true" aria-label="${esc(editing ? tr('roles.modalEditTitle') : tr('roles.modalCreateTitle'))}">
                <div class="ges-gw-modal-head">
                    <h3 class="ges-gw-modal-title">${esc(editing ? tr('roles.modalEditTitle') : tr('roles.modalCreateTitle'))}${editing ? ` — ${esc(draft.role_id)}` : ''}</h3>
                    <button type="button" class="ges-gw-btn ges-gw-btn-sm" data-action="close-role-modal" aria-label="${esc(tr('common.cancel'))}">
                        <i class="fa-solid fa-xmark" aria-hidden="true"></i>
                    </button>
                </div>
                ${modal.error ? renderAlert(modal.error, 'err') : ''}
                <form id="ges-gw-role-form" class="ges-gw-form" data-form="role" autocomplete="off">
                    <div class="ges-gw-form-grid">
                        <div class="ges-gw-field">
                            <label for="ges-gw-role-id">${esc(tr('roles.roleId'))}</label>
                            <input class="ges-gw-input" id="ges-gw-role-id" type="text" data-form-field="role_id"
                                value="${esc(draft.role_id)}" placeholder="senior-dev" ${editing ? 'readonly' : ''} autocomplete="off">
                            <span class="ges-gw-hint">${esc(tr('roles.roleIdHint'))}</span>
                        </div>
                        <div class="ges-gw-field">
                            <label for="ges-gw-role-display-name">${esc(tr('roles.displayName'))}</label>
                            <input class="ges-gw-input" id="ges-gw-role-display-name" type="text" data-form-field="display_name"
                                value="${esc(draft.display_name)}" placeholder="Senior Developer" autocomplete="off">
                        </div>
                        <div class="ges-gw-field ges-gw-field-full">
                            <label for="ges-gw-role-description">${esc(tr('roles.description'))}</label>
                            <textarea class="ges-gw-textarea" id="ges-gw-role-description" data-form-field="description" style="font-family:var(--font-sans);min-height:56px;">${esc(draft.description)}</textarea>
                        </div>
                        <div class="ges-gw-field">
                            <label for="ges-gw-role-base-role">${esc(tr('roles.baseRoleSelect'))}</label>
                            <select class="ges-gw-select" id="ges-gw-role-base-role" data-form-field="base_role">
                                ${baseRoles.map(role => `<option value="${esc(role)}" ${role === draft.base_role ? 'selected' : ''}>${esc(role)}</option>`).join('')}
                            </select>
                        </div>
                        <div class="ges-gw-field">
                            <label for="ges-gw-role-default-route">${esc(tr('roles.defaultRoute'))}</label>
                            <input class="ges-gw-input" id="ges-gw-role-default-route" type="text" data-form-field="default_route"
                                value="${esc(draft.default_route)}" placeholder="/app/overview" autocomplete="off">
                            <span class="ges-gw-hint">${esc(tr('roles.defaultRouteHint'))}</span>
                        </div>
                        <div class="ges-gw-field">
                            <label class="ges-gw-check" for="ges-gw-role-creatable-pm">
                                <input id="ges-gw-role-creatable-pm" type="checkbox" data-form-field="creatable_by_pm" ${draft.creatable_by_pm ? 'checked' : ''}>
                                ${esc(tr('roles.creatableByPm'))}
                            </label>
                        </div>
                        <div class="ges-gw-field">
                            <label class="ges-gw-check" for="ges-gw-role-llm-enabled">
                                <input id="ges-gw-role-llm-enabled" type="checkbox" data-form-field="llm_enabled" ${draft.llm_enabled ? 'checked' : ''}>
                                ${esc(tr('roles.llmEnabledLabel'))}
                            </label>
                        </div>
                    </div>
                    <div>
                        <div class="ges-gw-card-head">
                            <div>
                                <h4>${esc(tr('roles.permissionsHeading'))}</h4>
                                <div class="ges-gw-hint">${esc(tr('roles.permissionsHint'))}</div>
                            </div>
                            <span class="ges-gw-count">${esc(String((draft.capabilities || []).length))}</span>
                        </div>
                        <div class="ges-perm-grid" style="margin-top:0.55rem;">${permGrid}</div>
                    </div>
                    <details class="ges-mcp-picker" open>
                        <summary class="ges-mcp-summary">
                            <span class="ges-mcp-summary-title">
                                <i class="fa-solid fa-plug" aria-hidden="true"></i>
                                <span>${esc(tr('roles.mcpHeading'))}</span>
                            </span>
                            <span class="ges-gw-count" data-role-mcp-count>${esc(String(selectedMcpCount))}</span>
                        </summary>
                        <div class="ges-gw-hint">${esc(tr('roles.mcpHint'))}</div>
                        <div class="ges-gw-actions ges-mcp-quick">
                            <button type="button" class="ges-gw-btn ges-gw-btn-sm${mcpAll ? ' ges-gw-btn-primary' : ''}" data-action="role-mcp-quick" data-mcp-mode="all">
                                <i class="fa-solid fa-asterisk" aria-hidden="true"></i> ${esc(tr('roles.mcpSelectAll'))}
                            </button>
                            <button type="button" class="ges-gw-btn ges-gw-btn-sm" data-action="role-mcp-quick" data-mcp-mode="read">
                                <i class="fa-solid fa-eye" aria-hidden="true"></i> ${esc(tr('roles.mcpReadOnly'))}
                            </button>
                            <button type="button" class="ges-gw-btn ges-gw-btn-sm" data-action="role-mcp-quick" data-mcp-mode="none">
                                <i class="fa-solid fa-ban" aria-hidden="true"></i> ${esc(tr('roles.mcpClear'))}
                            </button>
                            <span class="ges-gw-hint" data-role-mcp-summary>${esc(tr('roles.mcpToolCount', { count: selectedMcpCount }))}</span>
                        </div>
                        ${mcpGroups.length
                            ? `<div class="ges-perm-grid ges-mcp-grid">${mcpGrid}</div>`
                            : `<div class="ges-gw-empty">${esc(tr('roles.mcpEmpty'))}</div>`}
                    </details>
                    <div>
                        <h4 style="margin-bottom:0.45rem;">${esc(tr('roles.quotas'))}</h4>
                        <div class="ges-gw-form-grid">
                            <div class="ges-gw-field">
                                <label for="ges-gw-role-rpm">${esc(tr('roles.rpm'))}</label>
                                <input class="ges-gw-input" id="ges-gw-role-rpm" type="number" min="0" data-form-field="default_rpm_limit" value="${esc(draft.default_rpm_limit)}">
                            </div>
                            <div class="ges-gw-field">
                                <label for="ges-gw-role-tpm">${esc(tr('roles.tpm'))}</label>
                                <input class="ges-gw-input" id="ges-gw-role-tpm" type="number" min="0" data-form-field="default_tpm_limit" value="${esc(draft.default_tpm_limit)}">
                            </div>
                            <div class="ges-gw-field">
                                <label for="ges-gw-role-daily">${esc(tr('roles.daily'))}</label>
                                <input class="ges-gw-input" id="ges-gw-role-daily" type="number" min="0" data-form-field="default_daily_token_limit" value="${esc(draft.default_daily_token_limit)}">
                            </div>
                            <div class="ges-gw-field">
                                <label for="ges-gw-role-concurrent">${esc(tr('roles.concurrent'))}</label>
                                <input class="ges-gw-input" id="ges-gw-role-concurrent" type="number" min="0" data-form-field="default_max_concurrent" value="${esc(draft.default_max_concurrent)}">
                            </div>
                            <div class="ges-gw-field">
                                <label for="ges-gw-role-queued">${esc(tr('roles.queued'))}</label>
                                <input class="ges-gw-input" id="ges-gw-role-queued" type="number" min="0" data-form-field="default_max_queued" value="${esc(draft.default_max_queued)}">
                            </div>
                            <div class="ges-gw-field">
                                <label for="ges-gw-role-min-interval">${esc(tr('roles.minInterval'))}</label>
                                <input class="ges-gw-input" id="ges-gw-role-min-interval" type="number" min="0" data-form-field="default_min_interval_ms" value="${esc(draft.default_min_interval_ms)}">
                            </div>
                        </div>
                    </div>
                    <div class="ges-gw-form-actions">
                        <button type="button" class="ges-gw-btn" data-action="close-role-modal">${esc(tr('common.cancel'))}</button>
                        <button type="submit" class="ges-gw-btn ges-gw-btn-primary" ${modal.saving ? 'disabled' : ''}>
                            <i class="fa-solid fa-floppy-disk" aria-hidden="true"></i> ${esc(tr('roles.saveRole'))}
                        </button>
                    </div>
                </form>
            </div>
        </div>
    `;
}

function renderUserPermsCardHtml() {
    const up = state.userPerm;
    let bodyHtml = '';
    if (up.loading) {
        bodyHtml = `<div class="ges-gw-loading">${esc(tr('common.loading'))}</div>`;
    } else if (up.error) {
        bodyHtml = renderAlert(up.error, 'err');
    } else if (!up.loaded) {
        bodyHtml = `<div class="ges-gw-empty">${esc(tr('roles.userPermNoUser'))}</div>`;
    } else {
        const selectedSet = new Set(up.selected || []);
        const addedSet = new Set(up.added || []);
        const removedSet = new Set(up.removed || []);
        const catalog = buildCatalogWithExtras([
            ...(up.roleDefault || []),
            ...(up.effective || []),
            ...(up.selected || [])
        ]);
        const groups = groupPermissions(catalog);
        const permGrid = groups.map(({ group, items }) => `
            <div class="ges-perm-group">
                <div class="ges-gw-card-head">
                    <h4>${esc(group)}</h4>
                    <span class="ges-gw-count">${esc(String(items.length))}</span>
                </div>
                ${items.map((item) => {
                    const checked = selectedSet.has(item.id);
                    const isAdded = addedSet.has(item.id);
                    const isRemoved = removedSet.has(item.id);
                    const itemCls = `ges-perm-item${isAdded ? ' is-added' : ''}${isRemoved ? ' is-removed' : ''}`;
                    const badgeText = isAdded ? tr('roles.added') : (isRemoved ? tr('roles.removed') : '');
                    return `
                        <label class="${itemCls}" data-user-perm-item="${esc(item.id)}">
                            <span class="ges-gw-perm-label">
                                <input type="checkbox" data-role="user-perm" data-cap-id="${esc(item.id)}" ${checked ? 'checked' : ''}>
                                <span class="ges-gw-perm-text">
                                    <span>${esc(item.label || item.id)} ${item.admin_only ? `<span class="ges-gw-badge ges-gw-badge-warn">${esc(tr('roles.adminOnly'))}</span>` : ''}</span>
                                    <span class="ges-gw-perm-id">${esc(item.id)}</span>
                                    ${item.description ? `<span class="ges-gw-perm-desc">${esc(item.description)}</span>` : ''}
                                    <span class="ges-gw-badge" data-user-perm-badge="${esc(item.id)}"${badgeText ? '' : ' hidden'}>${esc(badgeText)}</span>
                                </span>
                            </span>
                        </label>
                    `;
                }).join('')}
            </div>
        `).join('');
        const stateBadge = up.customized
            ? `<span class="ges-badge-custom">${esc(tr('roles.userPermCustomized'))}</span>`
            : `<span class="ges-badge-system">${esc(tr('roles.userPermDefault'))}</span>`;
        const addedSummary = (up.added || []).map(id => `<span class="ges-gw-badge ges-gw-badge-ok">+${esc(id)}</span>`).join('');
        const removedSummary = (up.removed || []).map(id => `<span class="ges-gw-badge ges-gw-badge-danger">-${esc(id)}</span>`).join('');

        const mcpCatalog = buildMcpCatalogWithExtras([
            ...(up.mcpDefaultSelected || []),
            ...(up.mcpSelected || []),
            ...(up.mcpEffective || [])
        ]);
        const mcpGroups = mcpToolGroupsWithItems(mcpCatalog, state.mcpToolGroups);
        const mcpMode = up.mcpMode || mcpScopeFromTools(up.mcpEffective || []).mode;
        const mcpSelectedSet = new Set(up.mcpSelected || []);
        const mcpAll = mcpMode === 'all';
        const mcpAddedSet = new Set(up.mcpAdded || []);
        const mcpRemovedSet = new Set(up.mcpRemoved || []);
        const selectedMcpCount = mcpAll ? mcpCatalog.length : (mcpMode === 'custom' ? mcpSelectedSet.size : 0);
        const mcpGrid = mcpGroups.map(({ label, items }) => `
            <div class="ges-perm-group">
                <div class="ges-gw-card-head">
                    <h4>${esc(label)}</h4>
                    <span class="ges-gw-count">${esc(String(items.length))}</span>
                </div>
                ${items.map((item) => {
                    const checked = mcpAll || (mcpMode === 'custom' && mcpSelectedSet.has(item.id));
                    const isAdded = mcpAddedSet.has(item.id);
                    const isRemoved = mcpRemovedSet.has(item.id);
                    const itemCls = `ges-perm-item ges-mcp-item${isAdded ? ' is-added' : ''}${isRemoved ? ' is-removed' : ''}`;
                    const badgeText = isAdded ? tr('roles.added') : (isRemoved ? tr('roles.removed') : '');
                    return `
                        <label class="${itemCls}" data-user-mcp-item="${esc(item.id)}">
                            <span class="ges-gw-perm-label">
                                <input type="checkbox" data-role="user-mcp" data-tool-id="${esc(item.id)}" ${checked ? 'checked' : ''}>
                                <span class="ges-gw-perm-text">
                                    <span class="ges-mcp-item-head">
                                        <span>${esc(item.label || item.id)}</span>
                                        ${mcpAccessBadgeHtml(item.access)}
                                        ${item.admin_only ? `<span class="ges-gw-badge ges-gw-badge-warn">${esc(tr('roles.adminOnly'))}</span>` : ''}
                                    </span>
                                    <span class="ges-gw-perm-id">${esc(item.id)}</span>
                                    ${item.description ? `<span class="ges-gw-perm-desc">${esc(item.description)}</span>` : ''}
                                    <span class="ges-gw-badge" data-user-mcp-badge="${esc(item.id)}"${badgeText ? '' : ' hidden'}>${esc(badgeText)}</span>
                                </span>
                            </span>
                        </label>
                    `;
                }).join('')}
            </div>
        `).join('');
        const mcpStateBadge = up.mcpCustomized
            ? `<span class="ges-badge-custom">${esc(tr('roles.mcpCustomized'))}</span>`
            : `<span class="ges-badge-system">${esc(tr('roles.mcpDefault'))}</span>`;
        const mcpAddedSummary = (up.mcpAdded || []).map(id => `<span class="ges-gw-badge ges-gw-badge-ok">+${esc(id)}</span>`).join('');
        const mcpRemovedSummary = (up.mcpRemoved || []).map(id => `<span class="ges-gw-badge ges-gw-badge-danger">-${esc(id)}</span>`).join('');
        bodyHtml = `
            <div class="ges-gw-user-perm-head">
                <span class="ges-gw-item-title">${esc(up.username)}</span>
                ${stateBadge}
                ${up.rolePreset ? `<span class="ges-gw-badge">${esc(tr('roles.userPermRole'))}: ${esc(up.rolePreset)}</span>` : ''}
            </div>
            ${(addedSummary || removedSummary) ? `
                <div class="ges-gw-actions">
                    ${addedSummary ? `<span class="ges-gw-hint">${esc(tr('roles.userPermAddedSummary'))}:</span> ${addedSummary}` : ''}
                    ${removedSummary ? `<span class="ges-gw-hint">${esc(tr('roles.userPermRemovedSummary'))}:</span> ${removedSummary}` : ''}
                </div>
            ` : ''}
            <div class="ges-gw-card-head">
                <div>
                    <h4>${esc(tr('roles.webPermHeading'))}</h4>
                    <div class="ges-gw-hint">${esc(tr('roles.webPermHint'))}</div>
                </div>
                <span class="ges-gw-count">${esc(String(selectedSet.size))}</span>
            </div>
            <div class="ges-perm-grid">${permGrid}</div>
            <div class="ges-mcp-picker">
                <div class="ges-gw-card-head">
                    <div>
                        <h4>${esc(tr('roles.mcpHeading'))}</h4>
                        <div class="ges-gw-hint">${esc(tr('roles.mcpHint'))}</div>
                    </div>
                    <div class="ges-gw-actions">
                        ${mcpStateBadge.replace('<span ', '<span data-user-mcp-state-badge ')}
                        <span class="ges-gw-count" data-user-mcp-count>${esc(String(selectedMcpCount))}</span>
                    </div>
                </div>
                <div class="ges-gw-actions ges-mcp-quick">
                    <button type="button" class="ges-gw-btn ges-gw-btn-sm${mcpAll ? ' ges-gw-btn-primary' : ''}" data-action="user-mcp-quick" data-mcp-mode="all">
                        <i class="fa-solid fa-asterisk" aria-hidden="true"></i> ${esc(tr('roles.mcpSelectAll'))}
                    </button>
                    <button type="button" class="ges-gw-btn ges-gw-btn-sm" data-action="user-mcp-quick" data-mcp-mode="read">
                        <i class="fa-solid fa-eye" aria-hidden="true"></i> ${esc(tr('roles.mcpReadOnly'))}
                    </button>
                    <button type="button" class="ges-gw-btn ges-gw-btn-sm" data-action="user-mcp-quick" data-mcp-mode="none">
                        <i class="fa-solid fa-ban" aria-hidden="true"></i> ${esc(tr('roles.mcpClear'))}
                    </button>
                </div>
                <div class="ges-gw-actions" data-user-mcp-diff-summary${(mcpAddedSummary || mcpRemovedSummary) ? '' : ' hidden'}>
                    ${mcpAddedSummary ? `<span class="ges-gw-hint">${esc(tr('roles.mcpAddedSummary'))}:</span> ${mcpAddedSummary}` : ''}
                    ${mcpRemovedSummary ? `<span class="ges-gw-hint">${esc(tr('roles.mcpRemovedSummary'))}:</span> ${mcpRemovedSummary}` : ''}
                </div>
                ${mcpGroups.length
                    ? `<div class="ges-perm-grid ges-mcp-grid">${mcpGrid}</div>`
                    : `<div class="ges-gw-empty">${esc(tr('roles.mcpEmpty'))}</div>`}
            </div>
            <div class="ges-gw-form-actions">
                <button type="button" class="ges-gw-btn ges-gw-btn-sm ges-gw-btn-primary" data-action="save-user-permissions" ${up.saving ? 'disabled' : ''}>
                    <i class="fa-solid fa-floppy-disk" aria-hidden="true"></i> ${esc(tr('roles.userPermSave'))}
                </button>
                <button type="button" class="ges-gw-btn ges-gw-btn-sm" data-action="reset-user-permissions" ${up.resetting ? 'disabled' : ''}>
                    <i class="fa-solid fa-rotate-left" aria-hidden="true"></i> ${esc(tr('roles.userPermReset'))}
                </button>
                <button type="button" class="ges-gw-btn ges-gw-btn-sm" data-action="reset-user-mcp" ${up.resetting ? 'disabled' : ''}>
                    <i class="fa-solid fa-plug-circle-xmark" aria-hidden="true"></i> ${esc(tr('roles.userPermResetMcp'))}
                </button>
            </div>
        `;
    }
    return `
        <div class="ges-gw-card">
            <div class="ges-gw-card-head">
                <div>
                    <h3>${esc(tr('roles.userPermTitle'))}</h3>
                    <div class="ges-gw-hint">${esc(tr('roles.userPermSubtitle'))}</div>
                </div>
            </div>
            <form id="ges-gw-userperm-form" class="ges-gw-actions" data-form="user-perms" autocomplete="off">
                <div class="ges-gw-field" style="min-width:220px;flex:1 1 220px;">
                    <label for="ges-gw-userperm-username">${esc(tr('roles.userPermLookup'))}</label>
                    <input class="ges-gw-input" id="ges-gw-userperm-username" type="text" data-role="user-perm-username"
                        value="${esc(up.username)}" placeholder="username" autocomplete="off">
                </div>
                <button type="submit" class="ges-gw-btn ges-gw-btn-primary" ${up.loading ? 'disabled' : ''}>
                    <i class="fa-solid fa-magnifying-glass" aria-hidden="true"></i> ${esc(tr('roles.userPermLoadBtn'))}
                </button>
            </form>
            ${bodyHtml}
        </div>
    `;
}

function renderRolesPanel() {
    const cardsHtml = state.roles.length
        ? state.roles.map(role => renderRoleCardHtml(role)).join('')
        : `<div class="ges-gw-empty">${esc(tr('roles.empty'))}</div>`;
    return `
        <div class="ges-gw-panel ${state.activePanel === 'roles' ? 'is-active' : ''}" id="${PANEL_IDS.roles}" role="tabpanel" aria-labelledby="${TAB_IDS.roles}">
            ${renderAlert(state.errors.roles, 'err')}
            ${renderAlert(state.formErrors.roles, 'err')}
            <div class="ges-gw-card">
                <div class="ges-gw-card-head">
                    <div>
                        <h3>${esc(tr('roles.title'))}</h3>
                        <div class="ges-gw-hint">${esc(tr('roles.subtitle'))}</div>
                    </div>
                    <div class="ges-gw-actions">
                        <span class="ges-gw-count">${esc(String(state.roles.length))}</span>
                        <button type="button" class="ges-gw-btn ges-gw-btn-sm ges-gw-btn-primary" data-action="create-role">
                            <i class="fa-solid fa-plus" aria-hidden="true"></i> ${esc(tr('roles.create'))}
                        </button>
                        <button type="button" class="ges-gw-btn ges-gw-btn-sm" data-action="reset-role-defaults" ${isBusy('reset-roles') ? 'disabled' : ''}>
                            <i class="fa-solid fa-rotate-left" aria-hidden="true"></i> ${esc(tr('roles.resetDefaults'))}
                        </button>
                    </div>
                </div>
                ${state.loading.roles ? `<div class="ges-gw-loading">${esc(tr('common.loading'))}</div>` : ''}
                <div class="ges-role-grid">${cardsHtml}</div>
            </div>
            ${renderUserPermsCardHtml()}
        </div>
    `;
}

function isSeedTokenBlockDetail(detail) {
    return /default[_\s]+seed[_\s]+token|rotate.*token/i.test(String(detail || ''));
}

function isSeedTokenBlocked() {
    const acct = workbench && typeof workbench.getAccount === 'function'
        ? workbench.getAccount()
        : null;
    return Boolean(acct && acct.has_default_token) || isSeedTokenBlockDetail(state.deniedDetail);
}

async function triggerSeedTokenUnlock() {
    if (state.unlocking) return;
    const rotateFn = (workbench && typeof workbench.rotateDefaultAdminToken === 'function'
        ? workbench.rotateDefaultAdminToken
        : (typeof window !== 'undefined' && window.PBWorkbench && typeof window.PBWorkbench.rotateDefaultAdminToken === 'function'
            ? window.PBWorkbench.rotateDefaultAdminToken
            : null));
    if (!rotateFn) {
        if (workbench && typeof workbench.showToast === 'function') {
            workbench.showToast(tr('msg.genericError'), 'error');
        }
        return;
    }
    state.unlocking = true;
    render();
    try {
        await rotateFn();
    } finally {
        state.unlocking = false;
        if (state.denied) render();
    }
}

function renderDeniedState() {
    const detailText = String(state.deniedDetail || '').trim();
    if (isSeedTokenBlocked()) {
        const busyAttr = state.unlocking ? 'disabled' : '';
        const ctaIcon = state.unlocking ? 'fa-spinner fa-spin' : 'fa-rotate';
        const ctaLabel = state.unlocking ? tr('gw.seedUnlock.busy') : tr('gw.seedUnlock.cta');
        return `
            <section class="ges-gw-shell ges-gw-denied" id="ges-gw-console" role="alert">
                <div class="ges-gw-denied-card ges-gw-unlock-card">
                    <i class="fa-solid fa-shield-halved" aria-hidden="true"></i>
                    <h2>${esc(tr('gw.seedUnlock.title'))}</h2>
                    <p>${esc(tr('gw.seedUnlock.body'))}</p>
                    ${detailText ? `<div class="ges-gw-denied-detail"><strong>${esc(tr('gw.seedUnlock.detailLabel'))}</strong> ${esc(detailText)}</div>` : ''}
                    <div class="ges-gw-unlock-actions">
                        <button type="button" class="ges-gw-btn ges-gw-btn-primary" id="ges-gw-rotate-seed-btn" data-action="rotate-seed-token" ${busyAttr}>
                            <i class="fa-solid ${ctaIcon}" aria-hidden="true"></i> ${esc(ctaLabel)}
                        </button>
                    </div>
                </div>
            </section>
        `;
    }
    return `
        <section class="ges-gw-shell ges-gw-denied" id="ges-gw-console" role="alert">
            <div class="ges-gw-denied-card">
                <i class="fa-solid fa-ban" aria-hidden="true"></i>
                <h2>${esc(tr('gw.denied.title'))}</h2>
                <p>${esc(tr('gw.denied.body'))}</p>
                ${detailText && detailText !== tr('gw.denied.title') ? `<div class="ges-gw-denied-detail">${esc(detailText)}</div>` : ''}
            </div>
        </section>
    `;
}

function renderTabButton(panel, icon, label, count) {
    const active = state.activePanel === panel;
    const id = TAB_IDS[panel];
    return `
        <button type="button" class="ges-gw-tab-btn${active ? ' is-active' : ''}" id="${id}"
            role="tab" aria-selected="${active ? 'true' : 'false'}" aria-controls="${PANEL_IDS[panel]}"
            data-action="switch-panel" data-panel="${panel}">
            <i class="fa-solid ${icon}" aria-hidden="true"></i>
            <span>${esc(label)}</span>
            <span class="ges-gw-count">${esc(String(count))}</span>
        </button>
    `;
}

function isHostTabVisible() {
    if (!hostContainer || typeof document === 'undefined') return false;
    if (!document.body || !document.body.contains(hostContainer)) return false;
    if (hostContainer.hidden) return false;
    if (hostContainer.classList && hostContainer.classList.contains('tab-content') && !hostContainer.classList.contains('active')) {
        return false;
    }
    return true;
}

function clearRoleModalPortal() {
    if (typeof document === 'undefined') return;
    const portal = document.getElementById('gesGwModalPortal');
    if (portal) {
        portal.innerHTML = '';
        portal.hidden = true;
    }
}

function observeHostVisibility(container) {
    if (typeof window === 'undefined' || !container) return;
    if (hostVisibilityObserver && hostVisibilityObserver._target === container) return;
    if (hostVisibilityObserver) {
        try { hostVisibilityObserver.disconnect(); } catch (_) { /* ignore */ }
        hostVisibilityObserver = null;
    }
    if (typeof MutationObserver === 'function') {
        const observer = new MutationObserver(() => {
            if (!isHostTabVisible()) {
                clearRoleModalPortal();
            } else if (!state.denied && state.roleModal) {
                syncRoleModalPortal();
            }
        });
        observer.observe(container, { attributes: true, attributeFilter: ['class', 'hidden'] });
        observer._target = container;
        hostVisibilityObserver = observer;
    }
}

let hostVisibilityObserver = null;

function syncRoleModalPortal() {
    if (typeof document === 'undefined' || !document.body) return;
    const html = (!state.denied && state.roleModal && isHostTabVisible()) ? renderRoleEditorModalHtml() : '';
    if (!html) {
        clearRoleModalPortal();
        return;
    }
    let portal = document.getElementById('gesGwModalPortal');
    if (!portal) {
        portal = document.createElement('div');
        portal.id = 'gesGwModalPortal';
        document.body.appendChild(portal);
    } else if (portal.parentNode !== document.body) {
        document.body.appendChild(portal);
    }
    bindEvents(portal);
    portal.hidden = false;
    portal.innerHTML = html;
}

function render() {
    if (!hostContainer || typeof document === 'undefined') return;
    if (state.denied) {
        hostContainer.innerHTML = renderDeniedState();
        syncRoleModalPortal();
        return;
    }
    const triggerId = state.activePanel === 'upstreams'
        ? TAB_IDS.upstreams
        : TAB_IDS[state.activePanel] || TAB_IDS.upstreams;
    const refreshDisabled = state.loading.all ? 'disabled' : '';
    const liveActiveCount = Number(state.liveSessions?.summary?.total_active) || 0;
    const panelHintKey = `gw.tabHint.${state.activePanel}`;
    const panelHint = tr(panelHintKey);
    hostContainer.innerHTML = `
        <div class="ges-gw-shell" id="ges-gw-console" data-active-panel="${esc(state.activePanel)}" data-trigger="${esc(triggerId)}">
            <div class="ges-gw-header">
                <div>
                    <h2 class="ges-gw-title">${esc(tr('gw.title'))}</h2>
                    <p class="ges-gw-subtitle">${esc(tr('gw.subtitle'))}</p>
                </div>
                <div class="ges-gw-header-actions">
                    <button type="button" class="ges-gw-btn" id="ges-gw-refresh-btn" data-action="refresh-all" ${refreshDisabled}>
                        <i class="fa-solid fa-rotate" aria-hidden="true"></i> ${esc(tr('common.refresh'))}
                    </button>
                </div>
            </div>
            <div class="ges-gw-tabs" id="ges-gw-tabs" role="tablist" aria-label="${esc(tr('gw.title'))}">
                ${renderTabButton('upstreams', 'fa-server', tr('gw.tab.upstreams'), state.upstreams.length)}
                ${renderTabButton('live', 'fa-tower-broadcast', tr('gw.tab.live'), liveActiveCount)}
                ${renderTabButton('aliases', 'fa-tags', tr('gw.tab.aliases'), state.models.length)}
                ${renderTabButton('policies', 'fa-shield-halved', tr('gw.tab.policies'), collectProjectIds().length)}
                ${renderTabButton('roles', 'fa-user-shield', tr('gw.tab.roles'), state.roles.length)}
                ${renderTabButton('settings', 'fa-lock', tr('gw.tab.settings'), state.settings ? 1 : 0)}
            </div>
            ${panelHint && panelHint !== panelHintKey ? `<p class="ges-gw-panel-hint">${esc(panelHint)}</p>` : ''}
            ${renderUpstreamsPanel()}
            ${renderLivePanel()}
            ${renderAliasesPanel()}
            ${renderPoliciesPanel()}
            ${renderRolesPanel()}
            ${renderSettingsPanel()}
        </div>
    `;
    syncRoleModalPortal();
}

async function apiRequest(path, options = {}) {
    const res = await workbench.apiFetch(path, options);
    if (res.status === 403) {
        let detail = '';
        try {
            if (workbench && typeof workbench.extractApiError === 'function') {
                detail = await workbench.extractApiError(res, '');
            }
        } catch (_) {
            detail = '';
        }
        const err = new Error(detail || tr('gw.denied.title'));
        err.status = 403;
        err.detail = detail;
        throw err;
    }
    if (!res.ok) {
        let message = '';
        try {
            if (workbench && typeof workbench.extractApiError === 'function') {
                message = await workbench.extractApiError(res, '');
            }
        } catch (_) {
            message = '';
        }
        const err = new Error(message || tr('msg.requestFailed', { status: res.status }));
        err.status = res.status;
        throw err;
    }
    if (res.status === 204) return null;
    try {
        return await res.json();
    } catch (_) {
        return null;
    }
}

function jsonRequestOptions(method, body) {
    return {
        method,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body)
    };
}

async function apiJsonRequest(path, options = {}) {
    if (workbench && typeof workbench.apiJson === 'function') {
        return workbench.apiJson(path, options);
    }
    if (PBWorkbench && typeof PBWorkbench.apiJson === 'function') {
        return PBWorkbench.apiJson(path, options);
    }
    return apiRequest(path, options);
}

function enterDeniedState(err = null) {
    clearLiveRefreshTimer();
    state.denied = true;
    const nextDetail = String((err && (err.detail || err.message)) || '').trim();
    if (nextDetail && (!state.deniedDetail || isSeedTokenBlockDetail(nextDetail))) {
        state.deniedDetail = nextDetail;
    }
    state.loaded = true;
    state.upstreams = [];
    state.models = [];
    state.queueStatus = [];
    state.liveSessions = emptyLiveSnapshot();
    state.liveLoadedAt = '';
    state.settings = null;
    state.smartContextStats = emptySmartContextStats();
    state.policy = null;
    state.testResults = {};
    state.syncResults = {};
    state.lockSet = new Set();
    state.roles = [];
    state.permissionCatalog = [];
    state.mcpToolCatalog = [];
    state.mcpToolGroups = [];
    state.roleModal = null;
    state.userPerm = emptyUserPermState();
    state.errors = { upstreams: '', live: '', aliases: '', queue: '', policy: '', roles: '', settings: '' };
    state.formErrors = { upstream: '', alias: '', policy: '', roles: '', settings: '', smartContext: '' };
}

function isOdcLockError(err) {
    if (!err || err.status !== 403) return false;
    const errCode = (err.response && err.response.headers && typeof err.response.headers.get === 'function')
        ? String(err.response.headers.get('X-Error-Code') || '').trim().toLowerCase()
        : '';
    if (errCode === 'odc_locked') return true;
    const text = String(err.detail || err.message || '');
    if (isSeedTokenBlockDetail(text)) return false;
    return /\blocked\b|odc_locked/i.test(text);
}

function handleError(err, formKey = '', { allowLockError = false } = {}) {
    if (err && err.status === 403) {
        if (allowLockError && isOdcLockError(err)) {
            const msg = err.message || tr('msg.settingsLocked');
            if (formKey) state.formErrors[formKey] = msg;
            workbench.showToast(msg, 'warning');
            return true;
        }
        enterDeniedState(err);
        render();
        return true;
    }
    const msg = (err && err.message) ? err.message : tr('msg.genericError');
    if (formKey) state.formErrors[formKey] = msg;
    if (workbench && typeof workbench.showToast === 'function') {
        workbench.showToast(msg, 'error');
    }
    return false;
}

function handleLoaderError(err, section) {
    if (err && err.status === 403) {
        enterDeniedState(err);
        return true;
    }
    const msg = (err && err.message) ? err.message : tr('msg.genericError');
    state.errors[section] = msg;
    return false;
}

async function loadUpstreams() {
    state.loading.upstreams = true;
    state.errors.upstreams = '';
    try {
        const data = await apiRequest('/admin/gateway/upstreams');
        if (state.denied) return;
        state.upstreams = normalizeListPayload(data, ['upstreams', 'items']);
    } catch (err) {
        if (handleLoaderError(err, 'upstreams')) return;
    } finally {
        state.loading.upstreams = false;
    }
}

async function loadModels() {
    state.loading.aliases = true;
    state.errors.aliases = '';
    try {
        const data = await apiRequest('/admin/gateway/models');
        if (state.denied) return;
        state.models = normalizeListPayload(data, ['models', 'aliases', 'items']);
    } catch (err) {
        if (handleLoaderError(err, 'aliases')) return;
    } finally {
        state.loading.aliases = false;
    }
}

async function loadQueueStatus() {
    state.loading.queue = true;
    state.errors.queue = '';
    try {
        const data = await apiRequest('/admin/gateway/queue-status');
        if (state.denied) return;
        state.queueStatus = normalizeQueuePayload(data);
        state.queueLoadedAt = new Date().toLocaleTimeString();
    } catch (err) {
        if (handleLoaderError(err, 'queue')) return;
    } finally {
        state.loading.queue = false;
    }
}

function clearLiveRefreshTimer() {
    if (liveRefreshTimer !== null) {
        clearInterval(liveRefreshTimer);
        liveRefreshTimer = null;
    }
}

function syncLiveRefreshTimer() {
    clearLiveRefreshTimer();
    const ms = Number(state.liveRefreshMs) || 0;
    if (!ms || state.denied || state.activePanel !== 'live' || !hostContainer) return;
    liveRefreshTimer = setInterval(() => {
        if (!hostContainer
            || hostContainer.isConnected === false
            || state.denied
            || state.activePanel !== 'live'
            || (hostContainer.classList
                && typeof hostContainer.classList.contains === 'function'
                && !hostContainer.classList.contains('active'))) {
            clearLiveRefreshTimer();
            return;
        }
        if (!state.loading.live) {
            loadLiveSessions({ silent: true });
        }
    }, ms);
}

async function loadLiveSessions({ silent = false, skipRender = false } = {}) {
    if (state.denied || state.loading.live) return;
    state.loading.live = true;
    state.errors.live = '';
    if (!silent && !skipRender) render();
    try {
        const data = await apiRequest('/admin/gateway/live-sessions');
        if (state.denied) return;
        state.liveSessions = normalizeLiveSessionsPayload(data);
        state.liveLoadedAt = new Date().toLocaleTimeString();
    } catch (err) {
        if (handleLoaderError(err, 'live')) return;
    } finally {
        state.loading.live = false;
        if (!skipRender) render();
    }
}

async function cancelUserLiveSessions(username) {
    const name = asString(username).trim();
    if (!name) return;
    const key = `cancel-user:${name}`;
    if (isBusy(key)) return;
    state.busy[key] = true;
    render();
    try {
        const data = await apiRequest(`/admin/gateway/live-sessions/user/${encodeURIComponent(name)}/cancel`, { method: 'POST' });
        if (state.denied) return;
        const count = data && typeof data === 'object' ? (Number(data.cancelled_count) || 0) : 0;
        if (workbench && typeof workbench.showToast === 'function') {
            workbench.showToast(tr('live.userCancelled', { count, username: name }), 'success', 3200);
        }
        await loadLiveSessions({ silent: true, skipRender: true });
    } catch (err) {
        if (err && err.status === 403) {
            enterDeniedState(err);
        } else if (workbench && typeof workbench.showToast === 'function') {
            workbench.showToast((err && err.message) || tr('msg.genericError'), 'error');
        }
    } finally {
        state.busy[key] = false;
        render();
    }
}

async function cancelLiveSession(requestId) {
    const rid = asString(requestId).trim();
    if (!rid) return;
    const key = `cancel-request:${rid}`;
    if (isBusy(key)) return;
    state.busy[key] = true;
    render();
    try {
        await apiRequest(`/admin/gateway/live-sessions/${encodeURIComponent(rid)}/cancel`, { method: 'POST' });
        if (state.denied) return;
        if (workbench && typeof workbench.showToast === 'function') {
            workbench.showToast(tr('live.cancelled'), 'success', 3000);
        }
        await loadLiveSessions({ silent: true, skipRender: true });
    } catch (err) {
        if (err && err.status === 403) {
            enterDeniedState(err);
        } else if (workbench && typeof workbench.showToast === 'function') {
            workbench.showToast((err && err.message) || tr('msg.genericError'), 'error');
        }
    } finally {
        state.busy[key] = false;
        render();
    }
}

async function loadSettings() {
    state.loading.settings = true;
    state.errors.settings = '';
    try {
        const data = await apiRequest('/admin/gateway/settings');
        if (state.denied) return;
        const settings = (data && typeof data === 'object' && data.settings && typeof data.settings === 'object')
            ? data.settings
            : (data && typeof data === 'object' ? data : {});
        state.settings = settings;
        state.lockSet = extractLockSet(data, settings);
        state.smartContextStats = normalizeSmartContextStats(
            (data && typeof data === 'object' && data.smart_context_stats)
            || (settings && settings.smart_context_stats)
            || null
        );
        state.settingsDraft = settingsToDraft(settings);
    } catch (err) {
        if (handleLoaderError(err, 'settings')) return;
    } finally {
        state.loading.settings = false;
    }
}

async function loadPolicy(projectId) {
    const pid = String(projectId || state.policyProject || 'default').trim() || 'default';
    state.policyProject = pid;
    if (!state.policyProjects.includes(pid)) state.policyProjects.push(pid);
    state.loading.policy = true;
    state.errors.policy = '';
    try {
        const data = await apiRequest(`/admin/gateway/project-policies/${encodeURIComponent(pid)}`);
        if (state.denied) return;
        const policy = (data && typeof data === 'object' && data.policy && typeof data.policy === 'object')
            ? data.policy
            : (data && typeof data === 'object' ? data : {});
        state.policy = policy;
        state.policyDraft = policyToDraft(policy);
        state.policyMissing = false;
    } catch (err) {
        if (err && err.status === 404) {
            state.policy = null;
            state.policyDraft = emptyPolicyDraft();
            state.policyMissing = true;
            state.errors.policy = '';
        } else if (handleLoaderError(err, 'policy')) {
            return;
        }
    } finally {
        state.loading.policy = false;
    }
}

async function loadRoles() {
    state.loading.roles = true;
    state.errors.roles = '';
    try {
        const data = await apiRequest('/admin/gateway/roles');
        if (state.denied) return;
        state.roles = normalizeListPayload(data, ['roles', 'items']);
        const catalogRaw = data && typeof data === 'object'
            ? (data.permission_catalog ?? data.catalog ?? data.permissions_catalog ?? [])
            : [];
        state.permissionCatalog = normalizePermissionCatalog(catalogRaw);
        if (!state.permissionCatalog.length) {
            const allCaps = [];
            state.roles.forEach((role) => {
                if (role && typeof role === 'object') {
                    allCaps.push(...stringList(role.capabilities));
                }
            });
            state.permissionCatalog = normalizePermissionCatalog(uniqueStrings(allCaps));
        }
        const mcpCatalogRaw = data && typeof data === 'object'
            ? (data.mcp_tool_catalog ?? data.mcp_tools ?? data.mcpTools ?? [])
            : [];
        state.mcpToolCatalog = normalizeMcpToolCatalog(mcpCatalogRaw);
        if (!state.mcpToolCatalog.length) {
            const discoveredMcp = [];
            state.roles.forEach((role) => {
                if (!role || typeof role !== 'object') return;
                discoveredMcp.push(...roleMcpScopeFromRaw(role.mcp_tools, role.allowed_tools).selected);
            });
            state.mcpToolCatalog = normalizeMcpToolCatalog(uniqueStrings(discoveredMcp));
        }
        const mcpGroupsRaw = data && typeof data === 'object'
            ? (data.mcp_tool_groups ?? data.mcp_groups ?? data.mcpGroups ?? [])
            : [];
        state.mcpToolGroups = normalizeMcpToolGroups(mcpGroupsRaw);
    } catch (err) {
        if (handleLoaderError(err, 'roles')) return;
    } finally {
        state.loading.roles = false;
    }
}

function openRoleModal(mode, roleId = '') {
    state.formErrors.roles = '';
    if (mode === 'edit') {
        const role = state.roles.find(item => asString(item && (item.role_id ?? item.id)) === String(roleId));
        if (!role) {
            if (workbench && typeof workbench.showToast === 'function') {
                workbench.showToast(tr('msg.genericError'), 'error');
            }
            return;
        }
        state.roleModal = {
            mode: 'edit',
            roleId: String(roleId),
            draft: roleToDraft(role),
            error: '',
            saving: false
        };
    } else {
        state.roleModal = {
            mode: 'create',
            roleId: '',
            draft: emptyRoleDraft(),
            error: '',
            saving: false
        };
    }
    render();
}

function closeRoleModal() {
    state.roleModal = null;
    render();
}

function rolePayloadFromDraft(draft, editing) {
    const d = draft && typeof draft === 'object' ? draft : {};
    const roleId = String(d.role_id || '').trim();
    const displayName = String(d.display_name || '').trim();
    if (!editing && !roleId) {
        throw new Error(tr('msg.required', { field: tr('roles.roleId') }));
    }
    if (!displayName) {
        throw new Error(tr('msg.required', { field: tr('roles.displayName') }));
    }
    const rpm = nullableIntFromRaw(d.default_rpm_limit, tr('roles.rpm'));
    const tpm = nullableIntFromRaw(d.default_tpm_limit, tr('roles.tpm'));
    const daily = nullableIntFromRaw(d.default_daily_token_limit, tr('roles.daily'));
    const concurrent = nullableIntFromRaw(d.default_max_concurrent, tr('roles.concurrent'));
    const queued = nullableIntFromRaw(d.default_max_queued, tr('roles.queued'));
    const interval = nullableIntFromRaw(d.default_min_interval_ms, tr('roles.minInterval'));
    const mcpMode = d.mcp_mode || mcpScopeFromTools(d.mcp_tools).mode;
    const mcpTools = mcpPayloadList(mcpMode, d.mcp_tools);
    const payload = {
        display_name: displayName,
        description: String(d.description || '').trim(),
        base_role: String(d.base_role || 'collaborator').trim() || 'collaborator',
        creatable_by_pm: toBool(d.creatable_by_pm, false),
        llm_enabled: toBool(d.llm_enabled, true),
        default_route: String(d.default_route || '').trim(),
        capabilities: uniqueStrings(d.capabilities),
        mcp_tools: mcpTools,
        allowed_tools: mcpPayloadAllowed(mcpMode, d.mcp_tools),
        default_rpm_limit: rpm,
        default_tpm_limit: tpm,
        default_daily_token_limit: daily,
        default_max_concurrent: concurrent,
        default_max_queued: queued,
        default_min_interval_ms: interval
    };
    if (!editing) payload.role_id = roleId;
    return payload;
}

async function saveRole() {
    const modal = state.roleModal;
    if (!modal || modal.saving) return;
    modal.error = '';
    let payload;
    try {
        payload = rolePayloadFromDraft(modal.draft, modal.mode === 'edit');
    } catch (err) {
        modal.error = err.message;
        if (workbench && typeof workbench.showToast === 'function') {
            workbench.showToast(err.message, 'warning');
        }
        render();
        return;
    }
    modal.saving = true;
    render();
    try {
        const path = modal.mode === 'edit'
            ? `/admin/gateway/roles/${encodeURIComponent(modal.roleId)}`
            : '/admin/gateway/roles';
        const method = modal.mode === 'edit' ? 'PATCH' : 'POST';
        await apiRequest(path, jsonRequestOptions(method, payload));
        if (state.denied) return;
        if (workbench && typeof workbench.showToast === 'function') {
            workbench.showToast(tr('roles.msgRoleSaved'), 'success', 3000);
        }
        state.roleModal = null;
        await loadRoles();
        if (state.userPerm.loaded && state.userPerm.username) {
            await loadUserPermissions(state.userPerm.username);
        }
    } catch (err) {
        if (err && err.status === 403) {
            enterDeniedState(err);
        } else if (state.roleModal) {
            state.roleModal.error = (err && err.message) || tr('msg.genericError');
            if (workbench && typeof workbench.showToast === 'function') {
                workbench.showToast(state.roleModal.error, 'error');
            }
        }
    } finally {
        if (state.roleModal) state.roleModal.saving = false;
        render();
    }
}

async function deleteRole(roleId) {
    const id = String(roleId || '').trim();
    if (!id) return;
    const role = state.roles.find(item => asString(item && (item.role_id ?? item.id)) === id);
    if (!role || toBool(role.is_system, false)) return;
    state.busy[`delete-role:${id}`] = true;
    render();
    try {
        const ok = await workbench.confirmAction({
            title: tr('roles.deleteConfirmTitle'),
            message: tr('roles.deleteConfirmMsg', { id }),
            confirmLabel: tr('roles.delete'),
            danger: true
        });
        if (!ok) return;
        await apiRequest(`/admin/gateway/roles/${encodeURIComponent(id)}`, { method: 'DELETE' });
        if (state.denied) return;
        if (workbench && typeof workbench.showToast === 'function') {
            workbench.showToast(tr('roles.msgRoleDeleted'), 'success', 3000);
        }
        if (state.roleModal && state.roleModal.mode === 'edit' && state.roleModal.roleId === id) {
            state.roleModal = null;
        }
        await loadRoles();
    } catch (err) {
        if (err && err.status === 403) {
            enterDeniedState(err);
        } else {
            workbench.showToast((err && err.message) || tr('msg.genericError'), 'error');
        }
    } finally {
        delete state.busy[`delete-role:${id}`];
        render();
    }
}

async function resetRoleDefaults() {
    if (isBusy('reset-roles')) return;
    state.busy['reset-roles'] = true;
    render();
    try {
        const ok = await workbench.confirmAction({
            title: tr('roles.resetConfirmTitle'),
            message: tr('roles.resetConfirmMsg'),
            confirmLabel: tr('roles.resetConfirmBtn'),
            danger: true
        });
        if (!ok) return;
        await apiRequest('/admin/gateway/roles/reset-defaults', { method: 'POST' });
        if (state.denied) return;
        if (workbench && typeof workbench.showToast === 'function') {
            workbench.showToast(tr('roles.msgRoleReset'), 'success', 3000);
        }
        await loadRoles();
    } catch (err) {
        if (err && err.status === 403) {
            enterDeniedState(err);
        } else {
            workbench.showToast((err && err.message) || tr('msg.genericError'), 'error');
        }
    } finally {
        state.busy['reset-roles'] = false;
        render();
    }
}

async function loadUserPermissions(username) {
    const name = String(username || '').trim();
    if (!name) {
        state.userPerm = emptyUserPermState();
        render();
        return;
    }
    state.userPerm = { ...emptyUserPermState(), username: name, loading: true };
    render();
    try {
        const data = await apiRequest(`/admin/gateway/users/${encodeURIComponent(name)}/permissions`);
        if (state.denied) return;
        state.userPerm = normalizeUserPermissionsPayload(data, name);
    } catch (err) {
        if (err && err.status === 403) {
            enterDeniedState(err);
        } else {
            state.userPerm.loading = false;
            state.userPerm.loaded = false;
            state.userPerm.error = (err && err.message) || tr('msg.genericError');
        }
    } finally {
        state.userPerm.loading = false;
        render();
    }
}

function updateUserPermItemDom(capId) {
    const up = state.userPerm;
    if (!hostContainer || !up || !up.loaded) return;
    const defaultSet = new Set(up.roleDefault || []);
    const selectedSet = new Set(up.selected || []);
    up.added = (up.selected || []).filter(id => !defaultSet.has(id));
    up.removed = (up.roleDefault || []).filter(id => !selectedSet.has(id));
    up.customized = up.added.length > 0 || up.removed.length > 0;
    const addedSet = new Set(up.added);
    const removedSet = new Set(up.removed);
    const labels = hostContainer.querySelectorAll('[data-user-perm-item]');
    for (const label of labels) {
        if (label.getAttribute('data-user-perm-item') !== capId) continue;
        const isAdded = addedSet.has(capId);
        const isRemoved = removedSet.has(capId);
        label.classList.toggle('is-added', isAdded);
        label.classList.toggle('is-removed', isRemoved);
        const badge = label.querySelector(`[data-user-perm-badge="${capId.replace(/"/g, '\\"')}"]`)
            || label.querySelector('[data-user-perm-badge]');
        if (badge) {
            const text = isAdded ? tr('roles.added') : (isRemoved ? tr('roles.removed') : '');
            badge.textContent = text;
            if (text) badge.removeAttribute('hidden');
            else badge.setAttribute('hidden', '');
        }
        break;
    }
}

function updateRoleMcpCountDom() {
    const portal = (typeof document !== 'undefined') ? document.getElementById('gesGwModalPortal') : null;
    const modalRoot = portal || hostContainer;
    if (!state.roleModal || !modalRoot) return;
    const draft = state.roleModal.draft || {};
    const mode = draft.mcp_mode || mcpScopeFromTools(draft.mcp_tools).mode;
    const allIds = adminMcpAllIds([draft.mcp_tools]);
    const count = mode === 'all'
        ? allIds.length
        : (mode === 'custom' ? parseMcpList(draft.mcp_tools).length : 0);
    modalRoot.querySelectorAll('[data-role-mcp-count]').forEach((el) => {
        el.textContent = String(count);
    });
    modalRoot.querySelectorAll('[data-role-mcp-summary]').forEach((el) => {
        el.textContent = tr('roles.mcpToolCount', { count });
    });
    modalRoot.querySelectorAll('[data-action="role-mcp-quick"]').forEach((btn) => {
        btn.classList.toggle('ges-gw-btn-primary', mode === 'all' && btn.getAttribute('data-mcp-mode') === 'all');
    });
}

function updateUserMcpItemDom(toolId) {
    const up = state.userPerm;
    if (!hostContainer || !up || !up.loaded) return;
    const allIds = adminMcpAllIds([
        up.mcpDefaultSelected || [],
        up.mcpSelected || [],
        up.mcpEffective || []
    ]);
    const diff = computeMcpDiff(
        up.mcpDefaultMode,
        up.mcpDefaultSelected,
        up.mcpMode,
        up.mcpSelected,
        allIds
    );
    up.mcpAdded = diff.added;
    up.mcpRemoved = diff.removed;
    up.mcpCustomized = diff.added.length > 0 || diff.removed.length > 0;
    const addedSet = new Set(up.mcpAdded);
    const removedSet = new Set(up.mcpRemoved);
    const labels = hostContainer.querySelectorAll('[data-user-mcp-item]');
    labels.forEach((label) => {
        const id = String(label.getAttribute('data-user-mcp-item') || '');
        const isAdded = addedSet.has(id);
        const isRemoved = removedSet.has(id);
        label.classList.toggle('is-added', isAdded);
        label.classList.toggle('is-removed', isRemoved);
        const badge = label.querySelector('[data-user-mcp-badge]');
        if (badge) {
            const text = isAdded ? tr('roles.added') : (isRemoved ? tr('roles.removed') : '');
            badge.textContent = text;
            if (text) badge.removeAttribute('hidden');
            else badge.setAttribute('hidden', '');
        }
    });
    const countEl = hostContainer.querySelector('[data-user-mcp-count]');
    if (countEl) {
        const count = up.mcpMode === 'all'
            ? allIds.length
            : (up.mcpMode === 'custom' ? (up.mcpSelected || []).length : 0);
        countEl.textContent = String(count);
    }
    const stateBadgeEl = hostContainer.querySelector('[data-user-mcp-state-badge]');
    if (stateBadgeEl) {
        stateBadgeEl.className = up.mcpCustomized ? 'ges-badge-custom' : 'ges-badge-system';
        stateBadgeEl.textContent = up.mcpCustomized ? tr('roles.mcpCustomized') : tr('roles.mcpDefault');
    }
    const diffEl = hostContainer.querySelector('[data-user-mcp-diff-summary]');
    if (diffEl) {
        const addedHtml = (up.mcpAdded || []).map(id => `<span class="ges-gw-badge ges-gw-badge-ok">+${esc(id)}</span>`).join('');
        const removedHtml = (up.mcpRemoved || []).map(id => `<span class="ges-gw-badge ges-gw-badge-danger">-${esc(id)}</span>`).join('');
        diffEl.innerHTML = (addedHtml ? `<span class="ges-gw-hint">${esc(tr('roles.mcpAddedSummary'))}:</span> ${addedHtml}` : '')
            + (removedHtml ? `<span class="ges-gw-hint">${esc(tr('roles.mcpRemovedSummary'))}:</span> ${removedHtml}` : '');
        if (addedHtml || removedHtml) diffEl.removeAttribute('hidden');
        else diffEl.setAttribute('hidden', '');
    }
    void toolId;
}

async function saveUserPermissions() {
    const up = state.userPerm;
    if (!up || !up.loaded || !up.username || up.saving || up.resetting) return;
    up.saving = true;
    up.error = '';
    render();
    const username = up.username;
    const payload = {
        capabilities: uniqueStrings(up.selected),
        mcp_tools: mcpPayloadList(up.mcpMode, up.mcpSelected),
        allowed_tools: mcpPayloadAllowed(up.mcpMode, up.mcpSelected),
        reset_to_role_default: false,
        reset_mcp_tools_to_role: false
    };
    if (up.rolePreset) payload.role_preset = up.rolePreset;
    try {
        await apiRequest(`/admin/gateway/users/${encodeURIComponent(username)}/permissions`, jsonRequestOptions('PUT', payload));
        if (state.denied) return;
        if (workbench && typeof workbench.showToast === 'function') {
            workbench.showToast(tr('roles.msgUserPermSaved'), 'success', 3000);
        }
        await loadUserPermissions(username);
    } catch (err) {
        if (err && err.status === 403) {
            enterDeniedState(err);
            render();
        } else {
            state.userPerm.saving = false;
            state.userPerm.error = (err && err.message) || tr('msg.genericError');
            if (workbench && typeof workbench.showToast === 'function') {
                workbench.showToast(state.userPerm.error, 'error');
            }
            render();
        }
    } finally {
        if (state.userPerm) state.userPerm.saving = false;
        if (!state.denied) render();
    }
}

async function resetUserPermissions() {
    const up = state.userPerm;
    if (!up || !up.username || up.saving || up.resetting) return;
    up.resetting = true;
    up.error = '';
    render();
    const username = up.username;
    const payload = {
        capabilities: [],
        reset_to_role_default: true,
        reset_mcp_tools_to_role: true
    };
    if (up.rolePreset) payload.role_preset = up.rolePreset;
    try {
        await apiRequest(`/admin/gateway/users/${encodeURIComponent(username)}/permissions`, jsonRequestOptions('PUT', payload));
        if (state.denied) return;
        if (workbench && typeof workbench.showToast === 'function') {
            workbench.showToast(tr('roles.msgUserPermReset'), 'success', 3000);
        }
        await loadUserPermissions(username);
    } catch (err) {
        if (err && err.status === 403) {
            enterDeniedState(err);
            render();
        } else {
            state.userPerm.resetting = false;
            state.userPerm.error = (err && err.message) || tr('msg.genericError');
            if (workbench && typeof workbench.showToast === 'function') {
                workbench.showToast(state.userPerm.error, 'error');
            }
            render();
        }
    } finally {
        if (state.userPerm) state.userPerm.resetting = false;
        if (!state.denied) render();
    }
}

async function resetUserMcpPermissions() {
    const up = state.userPerm;
    if (!up || !up.loaded || !up.username || up.saving || up.resetting) return;
    up.resetting = true;
    up.error = '';
    render();
    const username = up.username;
    const payload = {
        reset_to_role_default: false,
        reset_mcp_tools_to_role: true
    };
    if (up.rolePreset) payload.role_preset = up.rolePreset;
    try {
        await apiRequest(`/admin/gateway/users/${encodeURIComponent(username)}/permissions`, jsonRequestOptions('PUT', payload));
        if (state.denied) return;
        if (workbench && typeof workbench.showToast === 'function') {
            workbench.showToast(tr('roles.msgUserMcpReset'), 'success', 3000);
        }
        await loadUserPermissions(username);
    } catch (err) {
        if (err && err.status === 403) {
            enterDeniedState(err);
            render();
        } else {
            state.userPerm.resetting = false;
            state.userPerm.error = (err && err.message) || tr('msg.genericError');
            if (workbench && typeof workbench.showToast === 'function') {
                workbench.showToast(state.userPerm.error, 'error');
            }
            render();
        }
    } finally {
        if (state.userPerm) state.userPerm.resetting = false;
        if (!state.denied) render();
    }
}

async function loadAll() {
    if (!workbench) return;
    state.loading.all = true;
    render();
    state.errors = { upstreams: '', live: '', aliases: '', queue: '', policy: '', roles: '', settings: '' };
    try {
        seedPolicyProjectsFromLocalContext();
        await loadTopologyProjectIds();
        const activeProject = getActiveProjectIdForPolicy();
        if (activeProject) state.contextProjectId = activeProject;
        seedPolicyProjectsFromLocalContext();
        state.policyProject = resolvePreferredPolicyProject();
        if (state.policyProject && !state.policyProjects.includes(state.policyProject)) {
            state.policyProjects.push(state.policyProject);
        }
    } catch (_) {
        // Best-effort topology/context seeding must never block the console.
    }
    await Promise.allSettled([
        loadUpstreams(),
        loadLiveSessions({ silent: true, skipRender: true }),
        loadModels(),
        loadQueueStatus(),
        loadSettings(),
        loadPolicy(state.policyProject),
        loadRoles()
    ]);
    state.loading.all = false;
    if (!state.denied) {
        state.loaded = true;
    }
    render();
}

function resetUpstreamDraft() {
    state.upstreamDraft = emptyUpstreamDraft();
    state.editingUpstreamId = '';
}

function resetAliasDraft() {
    state.aliasDraft = emptyAliasDraft();
    state.editingAliasId = '';
}

function upstreamPayloadFromDraft(draft, editing) {
    const upstreamId = String(draft.upstream_id || '').trim();
    const displayName = String(draft.display_name || '').trim();
    const baseUrl = String(draft.base_url || '').trim();
    if (!upstreamId) throw new Error(tr('msg.required', { field: tr('upstream.id') }));
    if (!displayName) throw new Error(tr('msg.required', { field: tr('upstream.displayName') }));
    if (!baseUrl) throw new Error(tr('msg.required', { field: tr('upstream.baseUrl') }));
    const maxConcurrent = nullableIntFromRaw(draft.max_concurrent_requests, tr('upstream.maxConcurrent'));
    const maxConcurrentPerUser = nullableIntFromRaw(draft.max_concurrent_per_user, tr('upstream.perUserConcurrent'));
    const maxQueuedPerUser = nullableIntFromRaw(draft.max_queued_per_user, tr('upstream.perUserQueue'));
    const minInterval = nullableIntFromRaw(draft.min_request_interval_ms, tr('upstream.minInterval'));
    const maxQueue = nullableIntFromRaw(draft.max_queue_size, tr('upstream.maxQueue'));
    const queueTimeout = nullableIntFromRaw(draft.queue_timeout_seconds, tr('upstream.queueTimeout'));
    const requestTimeout = nullableIntFromRaw(draft.request_timeout_seconds, tr('upstream.requestTimeout'));
    const priority = nullableIntFromRaw(draft.priority, tr('upstream.priority'));
    const apiKey = String(draft.api_key || '').trim();
    const base = {
        display_name: displayName,
        base_url: baseUrl,
        provider_type: String(draft.provider_type || 'lmstudio').trim() || 'lmstudio',
        max_concurrent_requests: maxConcurrent,
        max_concurrent_per_user: maxConcurrentPerUser === null ? 2 : maxConcurrentPerUser,
        max_queued_per_user: maxQueuedPerUser === null ? 5 : maxQueuedPerUser,
        min_request_interval_ms: minInterval === null ? 0 : minInterval,
        max_queue_size: maxQueue,
        queue_timeout_seconds: queueTimeout,
        request_timeout_seconds: requestTimeout,
        priority: priority
    };
    if (editing) {
        const patch = { ...base, is_enabled: Boolean(draft.is_enabled) };
        if (apiKey) patch.rotate_api_key = apiKey;
        return patch;
    }
    const create = { upstream_id: upstreamId, ...base, is_enabled: Boolean(draft.is_enabled) };
    if (apiKey) create.api_key = apiKey;
    return create;
}

async function saveUpstream() {
    if (isBusy('save-upstream')) return;
    state.formErrors.upstream = '';
    let payload;
    try {
        payload = upstreamPayloadFromDraft(state.upstreamDraft, Boolean(state.editingUpstreamId));
    } catch (err) {
        state.formErrors.upstream = err.message;
        workbench.showToast(err.message, 'warning');
        render();
        return;
    }
    state.busy['save-upstream'] = true;
    render();
    try {
        if (state.editingUpstreamId) {
            await apiRequest(`/admin/gateway/upstreams/${encodeURIComponent(state.editingUpstreamId)}`, jsonRequestOptions('PATCH', payload));
        } else {
            await apiRequest('/admin/gateway/upstreams', jsonRequestOptions('POST', payload));
        }
        resetUpstreamDraft();
        workbench.showToast(tr('msg.saved'), 'success', 3200);
        await Promise.allSettled([loadUpstreams(), loadQueueStatus()]);
    } catch (err) {
        if (!handleError(err, 'upstream')) {
            // Error already surfaced in form and toast.
        }
    } finally {
        state.busy['save-upstream'] = false;
        render();
    }
}

async function deleteUpstream(upstreamId, force = false) {
    if (!upstreamId) return;
    const id = String(upstreamId);
    if (!force) {
        const ok = await workbench.confirmAction({
            title: tr('upstream.deleteConfirmTitle'),
            message: tr('upstream.deleteConfirmMsg', { id }),
            confirmLabel: tr('common.delete'),
            danger: true
        });
        if (!ok) return;
    }
    state.busy['delete-upstream'] = true;
    render();
    try {
        const url = `/admin/gateway/upstreams/${encodeURIComponent(id)}${force ? '?force=true' : ''}`;
        await apiRequest(url, { method: 'DELETE' });
        if (state.editingUpstreamId === id) resetUpstreamDraft();
        delete state.testResults[id];
        delete state.syncResults[id];
        workbench.showToast(tr('msg.deleted'), 'success', 3200);
        await Promise.allSettled([loadUpstreams(), loadModels(), loadQueueStatus()]);
    } catch (err) {
        if (err && err.status === 409 && !force) {
            state.busy['delete-upstream'] = false;
            const okForce = await workbench.confirmAction({
                title: tr('upstream.forceDeleteTitle'),
                message: tr('upstream.forceDeleteMsg', { id }),
                confirmLabel: tr('upstream.forceDeleteBtn'),
                danger: true
            });
            if (okForce) {
                await deleteUpstream(id, true);
                return;
            }
            render();
            return;
        }
        if (err && err.status === 403) {
            enterDeniedState(err);
            render();
        } else {
            workbench.showToast((err && err.message) || tr('msg.genericError'), 'error');
        }
    } finally {
        state.busy['delete-upstream'] = false;
        render();
    }
}

async function testUpstream(upstreamId) {
    if (!upstreamId) return;
    const id = String(upstreamId);
    const key = `test:${id}`;
    if (isBusy(key)) return;
    state.busy[key] = true;
    render();
    try {
        const data = await apiRequest(`/admin/gateway/upstreams/${encodeURIComponent(id)}/test`, { method: 'POST' });
        const status = data && typeof data === 'object'
            ? asString(data.health_status || data.status || (toBool(data.ok, false) ? 'healthy' : ''))
            : '';
        const message = data && typeof data === 'object' && data.message
            ? asString(data.message)
            : (status || tr('upstream.testOk'));
        state.testResults[id] = message;
        if (workbench && typeof workbench.showToast === 'function') {
            workbench.showToast(message, 'success', 3600);
        }
        await Promise.allSettled([loadUpstreams(), loadQueueStatus()]);
    } catch (err) {
        if (err && err.status === 403) {
            enterDeniedState(err);
        } else {
            const msg = (err && err.message) || tr('upstream.testFailed');
            state.testResults[id] = msg;
            workbench.showToast(msg, 'error');
        }
    } finally {
        state.busy[key] = false;
        render();
    }
}

async function syncUpstreamModels(upstreamId) {
    if (!upstreamId) return;
    const id = String(upstreamId);
    const key = `sync:${id}`;
    if (isBusy(key)) return;
    state.busy[key] = true;
    render();
    try {
        const data = await apiRequest(`/admin/gateway/upstreams/${encodeURIComponent(id)}/sync-models`, { method: 'POST' });
        if (state.denied) return;
        const normalized = normalizeSyncPayload(data);
        state.syncResults[id] = normalized;
        workbench.showToast(tr('upstream.syncDone'), 'success', 3600);
    } catch (err) {
        if (err && err.status === 403) {
            enterDeniedState(err);
        } else {
            workbench.showToast((err && err.message) || tr('msg.genericError'), 'error');
        }
    } finally {
        state.busy[key] = false;
        render();
    }
}

function startEditUpstream(upstreamId) {
    const id = String(upstreamId || '');
    const upstream = state.upstreams.find(item => asString(item && item.upstream_id) === id);
    if (!upstream) return;
    state.upstreamDraft = upstreamToDraft(upstream);
    state.editingUpstreamId = id;
    state.formErrors.upstream = '';
    state.errors.upstreams = '';
    render();
}

function startEditAlias(aliasId) {
    const id = String(aliasId || '');
    const model = state.models.find(item => asString(item && item.alias_id) === id);
    if (!model) return;
    state.aliasDraft = aliasToDraft(model);
    state.editingAliasId = id;
    state.formErrors.alias = '';
    state.errors.aliases = '';
    render();
}

function useSyncModel(upstreamId, modelName, suggestedAlias) {
    const uid = String(upstreamId || '');
    const rawModel = String(modelName || '');
    const alias = String(suggestedAlias || '');
    state.aliasDraft = {
        ...emptyAliasDraft(),
        alias_id: alias,
        display_name: alias || rawModel,
        upstream_id: uid,
        upstream_model_name: rawModel
    };
    state.editingAliasId = '';
    state.formErrors.alias = '';
    state.errors.aliases = '';
    state.activePanel = 'aliases';
    render();
}

function aliasPayloadFromDraft(draft) {
    const aliasId = String(draft.alias_id || '').trim();
    const displayName = String(draft.display_name || '').trim();
    const upstreamId = String(draft.upstream_id || '').trim();
    const upstreamModel = String(draft.upstream_model_name || '').trim();
    if (!aliasId) throw new Error(tr('msg.required', { field: tr('alias.aliasId') }));
    if (!displayName) throw new Error(tr('msg.required', { field: tr('alias.displayName') }));
    if (!upstreamId) throw new Error(tr('msg.required', { field: tr('alias.upstream') }));
    if (!upstreamModel) throw new Error(tr('msg.required', { field: tr('alias.upstreamModel') }));
    const contextLength = nullableIntFromRaw(draft.context_length, tr('alias.contextLength'));
    const maxInput = nullableIntFromRaw(draft.max_input_tokens, tr('alias.maxInput'));
    return {
        alias_id: aliasId,
        display_name: displayName,
        upstream_id: upstreamId,
        upstream_model_name: upstreamModel,
        model_type: String(draft.model_type || 'chat').trim() || 'chat',
        context_length: contextLength,
        max_input_tokens: maxInput,
        supports_tools: Boolean(draft.supports_tools),
        supports_vision: Boolean(draft.supports_vision),
        min_role_tier: String(draft.min_role_tier || 'trainee').trim() || 'trainee',
        is_enabled: Boolean(draft.is_enabled)
    };
}

async function saveAlias() {
    if (isBusy('save-alias')) return;
    state.formErrors.alias = '';
    let payload;
    try {
        payload = aliasPayloadFromDraft(state.aliasDraft);
    } catch (err) {
        state.formErrors.alias = err.message;
        workbench.showToast(err.message, 'warning');
        render();
        return;
    }
    state.busy['save-alias'] = true;
    render();
    try {
        if (state.editingAliasId) {
            await apiRequest(`/admin/gateway/models/${encodeURIComponent(state.editingAliasId)}`, jsonRequestOptions('PATCH', payload));
        } else {
            await apiRequest('/admin/gateway/models', jsonRequestOptions('POST', payload));
        }
        resetAliasDraft();
        workbench.showToast(tr('msg.saved'), 'success', 3200);
        await loadModels();
    } catch (err) {
        handleError(err, 'alias');
    } finally {
        state.busy['save-alias'] = false;
        render();
    }
}

async function deleteAlias(aliasId) {
    if (!aliasId) return;
    const id = String(aliasId);
    const ok = await workbench.confirmAction({
        title: tr('alias.deleteConfirmTitle'),
        message: tr('alias.deleteConfirmMsg', { id }),
        confirmLabel: tr('common.delete'),
        danger: true
    });
    if (!ok) return;
    state.busy['delete-alias'] = true;
    render();
    try {
        await apiRequest(`/admin/gateway/models/${encodeURIComponent(id)}`, { method: 'DELETE' });
        if (state.editingAliasId === id) resetAliasDraft();
        workbench.showToast(tr('msg.deleted'), 'success', 3200);
        await loadModels();
    } catch (err) {
        handleError(err, 'alias');
    } finally {
        state.busy['delete-alias'] = false;
        render();
    }
}

function policyPayloadFromDraft(draft) {
    const allowedModels = parseListText(draft.allowed_models);
    const maxRpm = nullableIntFromRaw(draft.max_rpm_limit, tr('policy.maxRpm'));
    const maxTpm = nullableIntFromRaw(draft.max_tpm_limit, tr('policy.maxTpm'));
    const maxDaily = nullableIntFromRaw(draft.max_daily_token_limit, tr('policy.maxDaily'));
    const projectDaily = nullableIntFromRaw(draft.project_daily_token_limit, tr('policy.projectDaily'));
    const maxConcurrent = nullableIntFromRaw(draft.max_concurrent_requests, tr('policy.maxConcurrent'));
    const maxConcurrentPerUser = nullableIntFromRaw(draft.max_concurrent_per_user, tr('policy.perUserConcurrent'));
    const maxQueuedPerUser = nullableIntFromRaw(draft.max_queued_per_user, tr('policy.perUserQueue'));
    const minInterval = nullableIntFromRaw(draft.min_request_interval_ms, tr('policy.minInterval'));
    if (maxConcurrentPerUser !== null && maxConcurrentPerUser < 1) {
        throw new Error(tr('msg.invalidNumber', { field: tr('policy.perUserConcurrent') }));
    }
    const maxTtl = nullableIntFromRaw(draft.max_key_ttl_days, tr('policy.maxKeyTtl'));
    if (maxTtl === null) throw new Error(tr('msg.required', { field: tr('policy.maxKeyTtl') }));
    let customPatterns = [];
    const customText = String(draft.custom_dlp_patterns || '').trim();
    if (customText) {
        try {
            customPatterns = JSON.parse(customText);
        } catch (_) {
            throw new Error(tr('msg.invalidJson', { field: tr('policy.customDlp') }));
        }
        if (!Array.isArray(customPatterns)) {
            throw new Error(tr('msg.invalidPatterns'));
        }
        customPatterns.forEach((item) => {
            if (!item || typeof item !== 'object' || Array.isArray(item)) {
                throw new Error(tr('msg.invalidPatterns'));
            }
        });
    }
    return {
        allow_all_models: Boolean(draft.allow_all_models),
        allowed_models: allowedModels,
        max_rpm_limit: maxRpm,
        max_tpm_limit: maxTpm,
        max_daily_token_limit: maxDaily,
        project_daily_token_limit: projectDaily,
        max_concurrent_requests: maxConcurrent === null ? 2 : maxConcurrent,
        max_concurrent_per_user: maxConcurrentPerUser,
        max_queued_per_user: maxQueuedPerUser,
        min_request_interval_ms: minInterval,
        max_key_ttl_days: maxTtl,
        block_secrets: Boolean(draft.block_secrets),
        block_db_passwords: Boolean(draft.block_db_passwords),
        block_jwt_tokens: Boolean(draft.block_jwt_tokens),
        custom_dlp_patterns: customPatterns
    };
}

async function savePolicy() {
    if (isBusy('save-policy')) return;
    state.formErrors.policy = '';
    let payload;
    try {
        payload = policyPayloadFromDraft(state.policyDraft);
    } catch (err) {
        state.formErrors.policy = err.message;
        workbench.showToast(err.message, 'warning');
        render();
        return;
    }
    const pid = state.policyProject || 'default';
    state.busy['save-policy'] = true;
    render();
    try {
        const data = await apiRequest(`/admin/gateway/project-policies/${encodeURIComponent(pid)}`, jsonRequestOptions('PUT', payload));
        if (state.denied) return;
        const policy = (data && typeof data === 'object' && data.policy && typeof data.policy === 'object')
            ? data.policy
            : (data && typeof data === 'object' ? data : payload);
        state.policy = policy;
        state.policyDraft = policyToDraft(policy);
        state.policyMissing = false;
        workbench.showToast(tr('msg.saved'), 'success', 3200);
    } catch (err) {
        handleError(err, 'policy');
    } finally {
        state.busy['save-policy'] = false;
        render();
    }
}

async function loadCustomProject() {
    const pid = String(state.customProjectInput || '').trim();
    if (!pid) {
        state.formErrors.policy = tr('msg.required', { field: tr('policy.project') });
        render();
        return;
    }
    state.formErrors.policy = '';
    state.busy.policy = true;
    render();
    try {
        if (!state.policyProjects.includes(pid)) state.policyProjects.push(pid);
        await loadPolicy(pid);
    } finally {
        state.busy.policy = false;
        render();
    }
}

function smartContextPayloadFromDraft(draft) {
    const payload = {};
    const profile = normalizeSmartContextProfile(draft.smart_context_profile);
    if (!isFieldLocked('smart_context_profile')) {
        if (!SMART_CONTEXT_PROFILES.includes(profile)) {
            throw new Error(tr('msg.required', { field: tr('settings.scProfile') }));
        }
        payload.smart_context_profile = profile;
    }
    if (!isFieldLocked('smart_context_target_tokens') && profile === 'custom') {
        const target = nullableIntFromRaw(draft.smart_context_target_tokens, tr('settings.scTargetTokens'));
        if (target === null || target < SMART_CONTEXT_MIN_TARGET_TOKENS || target > SMART_CONTEXT_MAX_TARGET_TOKENS) {
            throw new Error(tr('msg.numberRange', {
                field: tr('settings.scTargetTokens'),
                min: SMART_CONTEXT_MIN_TARGET_TOKENS.toLocaleString('en-US'),
                max: SMART_CONTEXT_MAX_TARGET_TOKENS.toLocaleString('en-US')
            }));
        }
        payload.smart_context_target_tokens = target;
    }
    const autoEnrich = Boolean(draft.smart_context_auto_enrich);
    if (!isFieldLocked('smart_context_auto_enrich')) {
        payload.smart_context_auto_enrich = autoEnrich;
    }
    if (!isFieldLocked('smart_context_enrich_max_tokens')) {
        if (autoEnrich) {
            const enrichMax = nullableIntFromRaw(draft.smart_context_enrich_max_tokens, tr('settings.scEnrichMaxTokens'));
            if (enrichMax === null || enrichMax < SMART_CONTEXT_MIN_ENRICH_TOKENS || enrichMax > SMART_CONTEXT_MAX_ENRICH_TOKENS) {
                throw new Error(tr('msg.numberRange', {
                    field: tr('settings.scEnrichMaxTokens'),
                    min: SMART_CONTEXT_MIN_ENRICH_TOKENS.toLocaleString('en-US'),
                    max: SMART_CONTEXT_MAX_ENRICH_TOKENS.toLocaleString('en-US')
                }));
            }
            payload.smart_context_enrich_max_tokens = enrichMax;
        } else {
            const rawStr = String(draft.smart_context_enrich_max_tokens ?? '').trim();
            if (/^\d+$/.test(rawStr)) {
                const parsed = Number(rawStr);
                if (Number.isSafeInteger(parsed)
                    && parsed >= SMART_CONTEXT_MIN_ENRICH_TOKENS
                    && parsed <= SMART_CONTEXT_MAX_ENRICH_TOKENS) {
                    payload.smart_context_enrich_max_tokens = parsed;
                }
            }
        }
    }
    return payload;
}

function settingsPayloadFromDraft(draft) {
    const payload = {};
    if (!isFieldLocked('audit_mode')) {
        const mode = String(draft.audit_mode || 'metadata_only').trim();
        if (mode !== 'metadata_only' && mode !== 'masked_preview') {
            throw new Error(tr('msg.required', { field: tr('settings.auditMode') }));
        }
        payload.audit_mode = mode;
    }
    const intFields = [
        ['audit_preview_chars', 'settings.auditPreviewChars', 0, 16384],
        ['audit_retention_days', 'settings.auditRetentionDays', 1, 3650],
        ['access_token_ttl_seconds', 'settings.accessTtl', 1, 31536000],
        ['refresh_token_ttl_seconds', 'settings.refreshTtl', 1, 31536000],
        ['default_max_concurrent_per_user', 'settings.defaultPerUserConcurrent', 1, 32],
        ['default_max_queued_per_user', 'settings.defaultPerUserQueue', 0, 100],
        ['default_min_request_interval_ms', 'settings.defaultMinInterval', 0, 60000]
    ];
    intFields.forEach(([field, labelKey, min, max]) => {
        if (isFieldLocked(field)) return;
        const value = nullableIntFromRaw(draft[field], tr(labelKey));
        if (value === null || value < min || value > max) {
            throw new Error(tr('msg.invalidNumber', { field: tr(labelKey) }));
        }
        payload[field] = value;
    });
    if (!isFieldLocked('block_secrets')) payload.block_secrets = Boolean(draft.block_secrets);
    if (!isFieldLocked('allow_device_flow')) payload.allow_device_flow = Boolean(draft.allow_device_flow);
    Object.assign(payload, smartContextPayloadFromDraft(draft));
    return payload;
}

async function saveSmartContextSettings() {
    if (isBusy('save-smart-context')) return;
    state.formErrors.smartContext = '';
    let payload;
    try {
        payload = smartContextPayloadFromDraft(state.settingsDraft);
    } catch (err) {
        state.formErrors.smartContext = err.message;
        if (workbench && typeof workbench.showToast === 'function') {
            workbench.showToast(err.message, 'warning');
        }
        render();
        return;
    }
    if (!Object.keys(payload).length) {
        state.formErrors.smartContext = tr('settings.scAllLocked');
        if (workbench && typeof workbench.showToast === 'function') {
            workbench.showToast(tr('settings.scAllLocked'), 'warning');
        }
        render();
        return;
    }
    state.busy['save-smart-context'] = true;
    render();
    try {
        const data = await apiJsonRequest('/admin/gateway/settings', jsonRequestOptions('PUT', payload));
        if (state.denied) return;
        const settings = (data && typeof data === 'object' && data.settings && typeof data.settings === 'object')
            ? data.settings
            : (data && typeof data === 'object' ? data : null);
        if (settings) {
            state.settings = settings;
            state.lockSet = extractLockSet(data, settings);
            if (data && typeof data === 'object' && data.smart_context_stats) {
                state.smartContextStats = normalizeSmartContextStats(data.smart_context_stats);
            } else if (settings.smart_context_stats) {
                state.smartContextStats = normalizeSmartContextStats(settings.smart_context_stats);
            }
            const nextSc = settingsToDraft(settings);
            state.settingsDraft.smart_context_profile = nextSc.smart_context_profile;
            state.settingsDraft.smart_context_target_tokens = nextSc.smart_context_target_tokens;
            state.settingsDraft.smart_context_auto_enrich = nextSc.smart_context_auto_enrich;
            state.settingsDraft.smart_context_enrich_max_tokens = nextSc.smart_context_enrich_max_tokens;
        } else {
            await loadSettings();
        }
        if (workbench && typeof workbench.showToast === 'function') {
            workbench.showToast(tr('settings.scSaved'), 'success', 3200);
        }
    } catch (err) {
        handleError(err, 'smartContext', { allowLockError: true });
    } finally {
        state.busy['save-smart-context'] = false;
        render();
    }
}

async function saveSettings() {
    if (isBusy('save-settings')) return;
    state.formErrors.settings = '';
    let payload;
    try {
        payload = settingsPayloadFromDraft(state.settingsDraft);
    } catch (err) {
        state.formErrors.settings = err.message;
        workbench.showToast(err.message, 'warning');
        render();
        return;
    }
    if (!Object.keys(payload).length) {
        state.formErrors.settings = tr('settings.allLocked');
        workbench.showToast(tr('settings.allLocked'), 'warning');
        render();
        return;
    }
    state.busy['save-settings'] = true;
    render();
    try {
        const data = await apiRequest('/admin/gateway/settings', jsonRequestOptions('PUT', payload));
        if (state.denied) return;
        const settings = (data && typeof data === 'object' && data.settings && typeof data.settings === 'object')
            ? data.settings
            : (data && typeof data === 'object' ? data : null);
        if (settings) {
            state.settings = settings;
            state.lockSet = extractLockSet(data, settings);
            if (data && typeof data === 'object' && data.smart_context_stats) {
                state.smartContextStats = normalizeSmartContextStats(data.smart_context_stats);
            } else if (settings.smart_context_stats) {
                state.smartContextStats = normalizeSmartContextStats(settings.smart_context_stats);
            }
            state.settingsDraft = settingsToDraft(settings);
        } else {
            await loadSettings();
        }
        workbench.showToast(tr('msg.saved'), 'success', 3200);
    } catch (err) {
        handleError(err, 'settings', { allowLockError: true });
    } finally {
        state.busy['save-settings'] = false;
        render();
    }
}

function handleFormInput(event) {
    const el = event.target;
    if (!el || typeof el.getAttribute !== 'function') return;
    const dataRole = el.getAttribute('data-role');
    if (dataRole === 'custom-project-input') {
        state.customProjectInput = el.value;
        return;
    }
    if (dataRole === 'user-perm-username') {
        state.userPerm.username = el.value;
        return;
    }
    if (dataRole === 'role-perm') {
        if (!state.roleModal) return;
        const permId = String(el.getAttribute('data-perm-id') || '').trim();
        if (!permId) return;
        const caps = new Set(stringList(state.roleModal.draft.capabilities));
        if (el.checked) caps.add(permId);
        else caps.delete(permId);
        state.roleModal.draft.capabilities = Array.from(caps);
        return;
    }
    if (dataRole === 'role-mcp-tool') {
        if (!state.roleModal || !state.roleModal.draft) return;
        const toolId = String(el.getAttribute('data-tool-id') || '').trim();
        if (!toolId) return;
        const draft = state.roleModal.draft;
        const currentScope = mcpScopeFromTools(draft.mcp_tools);
        const mode = draft.mcp_mode || currentScope.mode;
        const baseSet = mode === 'all'
            ? new Set(adminMcpAllIds([draft.mcp_tools]))
            : (mode === 'none' ? new Set() : new Set(currentScope.selected));
        if (el.checked) baseSet.add(toolId);
        else baseSet.delete(toolId);
        draft.mcp_mode = baseSet.size ? 'custom' : 'none';
        draft.mcp_tools = Array.from(baseSet);
        updateRoleMcpCountDom();
        return;
    }
    if (dataRole === 'user-perm') {
        if (!state.userPerm || !state.userPerm.loaded) return;
        const capId = String(el.getAttribute('data-cap-id') || '').trim();
        if (!capId) return;
        const selected = new Set(stringList(state.userPerm.selected));
        if (el.checked) selected.add(capId);
        else selected.delete(capId);
        state.userPerm.selected = Array.from(selected);
        updateUserPermItemDom(capId);
        return;
    }
    if (dataRole === 'user-mcp') {
        if (!state.userPerm || !state.userPerm.loaded) return;
        const toolId = String(el.getAttribute('data-tool-id') || '').trim();
        if (!toolId) return;
        const up = state.userPerm;
        const allIds = adminMcpAllIds([
            up.mcpDefaultSelected || [],
            up.mcpSelected || [],
            up.mcpEffective || []
        ]);
        const baseSet = up.mcpMode === 'all'
            ? new Set(allIds)
            : new Set(up.mcpSelected || []);
        if (el.checked) baseSet.add(toolId);
        else baseSet.delete(toolId);
        const filtered = Array.from(baseSet).filter(id => id !== '*' && id !== '__none__');
        up.mcpSelected = filtered;
        up.mcpMode = filtered.length ? 'custom' : 'none';
        updateUserMcpItemDom(toolId);
        return;
    }
    const formEl = typeof el.closest === 'function' ? el.closest('form[data-form]') : null;
    const field = el.getAttribute('data-form-field');
    if (!formEl || !field) return;
    const form = formEl.getAttribute('data-form');
    const value = el.type === 'checkbox' ? Boolean(el.checked) : el.value;
    if (form === 'upstream') {
        state.upstreamDraft[field] = value;
    } else if (form === 'alias') {
        state.aliasDraft[field] = value;
    } else if (form === 'policy') {
        state.policyDraft[field] = value;
    } else if (form === 'role') {
        if (state.roleModal && state.roleModal.draft) {
            state.roleModal.draft[field] = value;
        }
    } else if (form === 'settings' || form === 'smart-context') {
        if (field === 'smart_context_profile') {
            state.settingsDraft[field] = normalizeSmartContextProfile(value);
        } else {
            state.settingsDraft[field] = value;
        }
    }
}

async function handleChange(event) {
    const el = event.target;
    if (!el || typeof el.getAttribute !== 'function') return;
    if (el.getAttribute('data-role') === 'live-refresh-select') {
        const ms = Number(el.value) || 0;
        state.liveRefreshMs = [0, 2000, 5000].includes(ms) ? ms : 0;
        syncLiveRefreshTimer();
        return;
    }
    if (el.getAttribute('data-role') === 'policy-project-select') {
        const pid = String(el.value || '').trim() || 'default';
        state.policyProject = pid;
        if (!state.policyProjects.includes(pid)) state.policyProjects.push(pid);
        state.formErrors.policy = '';
        state.busy.policy = true;
        render();
        try {
            await loadPolicy(pid);
        } finally {
            state.busy.policy = false;
            render();
        }
        return;
    }
    handleFormInput(event);
    const formEl = typeof el.closest === 'function' ? el.closest('form[data-form]') : null;
    const formName = formEl ? formEl.getAttribute('data-form') : '';
    const field = el.getAttribute('data-form-field');
    if ((formName === 'settings' || formName === 'smart-context')
        && (field === 'smart_context_profile' || field === 'smart_context_auto_enrich')) {
        const focusId = el.id || '';
        render();
        if (focusId) {
            const portal = (typeof document !== 'undefined') ? document.getElementById('gesGwModalPortal') : null;
            const restored = (portal && portal.querySelector(`#${focusId}`))
                || (hostContainer && typeof hostContainer.querySelector === 'function' ? hostContainer.querySelector(`#${focusId}`) : null);
            if (restored && typeof restored.focus === 'function') {
                restored.focus();
            }
        }
    }
}

async function handleFormSubmit(event) {
    const formEl = event.target && typeof event.target.closest === 'function'
        ? event.target.closest('form[data-form]')
        : null;
    if (!formEl) return;
    event.preventDefault();
    const form = formEl.getAttribute('data-form');
    if (form === 'upstream') {
        await saveUpstream();
    } else if (form === 'alias') {
        await saveAlias();
    } else if (form === 'policy') {
        await savePolicy();
    } else if (form === 'role') {
        await saveRole();
    } else if (form === 'user-perms') {
        const input = hostContainer ? hostContainer.querySelector('#ges-gw-userperm-username') : null;
        const username = input ? String(input.value || '').trim() : String(state.userPerm.username || '').trim();
        state.userPerm.username = username;
        await loadUserPermissions(username);
    } else if (form === 'settings') {
        await saveSettings();
    } else if (form === 'smart-context') {
        await saveSmartContextSettings();
    }
}

function handleClick(event) {
    const target = event.target && typeof event.target.closest === 'function'
        ? event.target.closest('[data-action]')
        : null;
    if (!target || !hostContainer || !hostContainer.contains(target)) return;
    const action = target.getAttribute('data-action');
    if (!action) return;
    const dataset = target.dataset || {};
    if (action === 'rotate-seed-token') {
        triggerSeedTokenUnlock();
    } else if (action === 'refresh-all') {
        if (state.loading.all || state.denied) return;
        loadAll();
    } else if (action === 'switch-panel') {
        const panel = target.getAttribute('data-panel');
        if (panel && PANEL_KEYS.includes(panel)) {
            state.activePanel = panel;
            render();
            if (panel === 'policies') {
                refreshPolicyProjectsFromTopology();
            }
            if (panel === 'live') {
                syncLiveRefreshTimer();
                loadLiveSessions({ silent: true });
            } else {
                clearLiveRefreshTimer();
            }
        }
    } else if (action === 'refresh-live') {
        if (!state.loading.live && !state.denied) {
            loadLiveSessions();
        }
    } else if (action === 'cancel-user-sessions') {
        cancelUserLiveSessions(dataset.username);
    } else if (action === 'cancel-live-session') {
        cancelLiveSession(dataset.requestId);
    } else if (action === 'cancel-upstream-edit') {
        resetUpstreamDraft();
        state.formErrors.upstream = '';
        render();
    } else if (action === 'edit-upstream') {
        startEditUpstream(dataset.upstreamId);
    } else if (action === 'delete-upstream') {
        deleteUpstream(dataset.upstreamId, false);
    } else if (action === 'test-upstream') {
        testUpstream(dataset.upstreamId);
    } else if (action === 'sync-upstream') {
        syncUpstreamModels(dataset.upstreamId);
    } else if (action === 'use-sync-model') {
        useSyncModel(dataset.upstreamId, dataset.modelName, dataset.suggestedAlias);
    } else if (action === 'refresh-queue') {
        if (isBusy('queue')) return;
        state.busy.queue = true;
        render();
        loadQueueStatus().finally(() => {
            state.busy.queue = false;
            if (!state.denied && workbench && typeof workbench.showToast === 'function') {
                workbench.showToast(tr('msg.queueRefreshed'), 'success', 2600);
            }
            render();
        });
    } else if (action === 'cancel-alias-edit') {
        resetAliasDraft();
        state.formErrors.alias = '';
        render();
    } else if (action === 'edit-alias') {
        startEditAlias(dataset.aliasId);
    } else if (action === 'delete-alias') {
        deleteAlias(dataset.aliasId);
    } else if (action === 'load-custom-project') {
        loadCustomProject();
    } else if (action === 'create-role') {
        openRoleModal('create');
    } else if (action === 'edit-role') {
        openRoleModal('edit', dataset.roleId);
    } else if (action === 'delete-role') {
        deleteRole(dataset.roleId);
    } else if (action === 'reset-role-defaults') {
        resetRoleDefaults();
    } else if (action === 'close-role-modal') {
        closeRoleModal();
    } else if (action === 'role-mcp-quick') {
        if (!state.roleModal || !state.roleModal.draft) return;
        const mode = target.getAttribute('data-mcp-mode') || 'all';
        const draft = state.roleModal.draft;
        if (mode === 'all') {
            draft.mcp_mode = 'all';
            draft.mcp_tools = ['*'];
        } else if (mode === 'read') {
            const readTools = (state.mcpToolCatalog || [])
                .filter(item => normalizeMcpAccess(item.access) === 'read')
                .map(item => item.id);
            draft.mcp_mode = readTools.length ? 'custom' : 'none';
            draft.mcp_tools = readTools;
        } else {
            draft.mcp_mode = 'none';
            draft.mcp_tools = [];
        }
        render();
    } else if (action === 'user-mcp-quick') {
        if (!state.userPerm || !state.userPerm.loaded) return;
        const mode = target.getAttribute('data-mcp-mode') || 'all';
        const up = state.userPerm;
        if (mode === 'all') {
            up.mcpMode = 'all';
            up.mcpSelected = [];
        } else if (mode === 'read') {
            const readTools = (state.mcpToolCatalog || [])
                .filter(item => normalizeMcpAccess(item.access) === 'read')
                .map(item => item.id);
            up.mcpMode = readTools.length ? 'custom' : 'none';
            up.mcpSelected = readTools;
        } else {
            up.mcpMode = 'none';
            up.mcpSelected = [];
        }
        const allIds = adminMcpAllIds([up.mcpDefaultSelected || [], up.mcpSelected || [], up.mcpEffective || []]);
        const diff = computeMcpDiff(up.mcpDefaultMode, up.mcpDefaultSelected, up.mcpMode, up.mcpSelected, allIds);
        up.mcpAdded = diff.added;
        up.mcpRemoved = diff.removed;
        up.mcpCustomized = diff.added.length > 0 || diff.removed.length > 0;
        render();
    } else if (action === 'save-user-permissions') {
        saveUserPermissions();
    } else if (action === 'reset-user-permissions') {
        resetUserPermissions();
    } else if (action === 'reset-user-mcp') {
        resetUserMcpPermissions();
    } else if (action === 'open-audit-usage') {
        if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        event.stopPropagation();
        if (workbench && typeof workbench.navigateTo === 'function') {
            workbench.navigateTo('/app/admin/audit?tab=usage');
        } else if (typeof window !== 'undefined' && window.location) {
            window.location.href = '/app/admin/audit?tab=usage';
        }
    }
}

function bindEvents(container) {
    if (!container || boundContainers.has(container)) return;
    boundContainers.add(container);
    container.addEventListener('click', handleClick);
    container.addEventListener('input', handleFormInput);
    container.addEventListener('change', handleChange);
    container.addEventListener('submit', handleFormSubmit);
}

function findHostContainer() {
    if (typeof document === 'undefined') return null;
    return document.getElementById('adminGatewayConsoleTab')
        || document.getElementById('adminGatewayTab');
}

/**
 * Lifecycle init — called once by app.js when the lazy module is first loaded.
 */
export async function init({ workbench: workbenchArg, container, route } = {}) {
    if (workbenchArg && typeof workbenchArg === 'object') {
        workbench = workbenchArg;
    }
    if (!initialized) {
        initialized = true;
        injectStyles();
    }
    const target = container || findHostContainer();
    if (target) {
        hostContainer = target;
        bindEvents(hostContainer);
        observeHostVisibility(hostContainer);
    }
    if (route && route.path) {
        const path = String(route.path);
        if (!state.activePanel && path.includes('gateway')) {
            state.activePanel = 'upstreams';
        }
    }
}

/**
 * Activate the `/app/admin/gateway` tab.
 */
export async function onActivate(payload = {}) {
    injectStyles();
    if (payload && payload.workbench && typeof payload.workbench === 'object') {
        workbench = payload.workbench;
    }
    const target = payload.container || payload.tabEl || findHostContainer();
    if (target) {
        hostContainer = target;
        bindEvents(hostContainer);
        observeHostVisibility(hostContainer);
    }
    if (!hostContainer) return;
    if (!workbench) workbench = PBWorkbench;

    const ctx = payload.context || (typeof workbench.getContext === 'function' ? workbench.getContext() : null) || {};
    const nextProject = String(ctx.projectId || 'default');
    const projectChanged = nextProject !== state.contextProjectId;
    state.contextProjectId = nextProject;
    if (!state.policyProjects.includes(nextProject)) state.policyProjects.push(nextProject);
    if (!state.policyProject || projectChanged) {
        state.policyProject = nextProject;
    }

    let searchParams = payload.searchParams;
    if (!searchParams && typeof window !== 'undefined' && window.location) {
        try {
            searchParams = new URLSearchParams(window.location.search);
        } catch (_) {
            searchParams = null;
        }
    }
    if (searchParams && typeof searchParams.get === 'function') {
        const requestedPanel = searchParams.get('panel') || searchParams.get('tab');
        if (requestedPanel && PANEL_KEYS.includes(requestedPanel)) {
            state.activePanel = requestedPanel;
        }
    }

    if (state.denied) {
        clearLiveRefreshTimer();
        render();
        return;
    }

    if (state.loading.all) {
        return;
    }

    let didReload = false;
    if (!state.loaded || projectChanged || contextDirty) {
        contextDirty = false;
        didReload = true;
        await loadAll();
    } else {
        render();
    }
    if (!state.denied && state.activePanel === 'live') {
        syncLiveRefreshTimer();
        if (!didReload) {
            await loadLiveSessions({ silent: true });
        }
    } else {
        clearLiveRefreshTimer();
    }
}

function registerTabHooks() {
    if (!PBWorkbench || typeof PBWorkbench.registerTabHooks !== 'function') return;
    TAB_HOOK_IDS.forEach((tabId) => {
        try {
            PBWorkbench.registerTabHooks(tabId, onActivate);
        } catch (_) {
            // Ignore duplicate or unavailable hook registration.
        }
    });
}

registerTabHooks();

if (PBWorkbench && typeof PBWorkbench.subscribeContext === 'function') {
    PBWorkbench.subscribeContext((nextCtx) => {
        const nextProject = String((nextCtx && nextCtx.projectId) || 'default');
        if (nextProject === state.contextProjectId) return;
        state.contextProjectId = nextProject;
        state.policyProject = nextProject;
        if (!state.policyProjects.includes(nextProject)) state.policyProjects.push(nextProject);
        contextDirty = true;
        if (hostContainer && typeof hostContainer.classList !== 'undefined' && hostContainer.classList.contains('active') && !state.denied) {
            contextDirty = false;
            loadAll();
        }
    });
}

if (PBWorkbench && typeof PBWorkbench.subscribeAccount === 'function') {
    PBWorkbench.subscribeAccount(() => {
        if (hostContainer && typeof hostContainer.classList !== 'undefined' && hostContainer.classList.contains('active') && state.loaded && !state.denied) {
            render();
        }
    });
}

function rerenderForLocale(nextRaw) {
    const next = String(nextRaw || '').trim().toLowerCase();
    if (next.startsWith('en')) lastEventLocale = 'en';
    else if (next.startsWith('vi')) lastEventLocale = 'vi';
    else lastEventLocale = '';
    if (hostContainer && typeof hostContainer.classList !== 'undefined' && hostContainer.classList.contains('active')) {
        render();
    }
}

subscribeLocale((next) => {
    rerenderForLocale(next);
});

if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
    window.addEventListener('pb:locale-changed', (evt) => {
        rerenderForLocale(evt?.detail?.locale);
    });
    window.addEventListener('pb:admin-unlocked', () => {
        state.denied = false;
        state.deniedDetail = '';
        state.unlocking = false;
        state.loaded = false;
        contextDirty = false;
        if (hostContainer && typeof hostContainer.classList !== 'undefined' && hostContainer.classList.contains('active')) {
            loadAll();
        }
    });
}

export default { init, onActivate };
