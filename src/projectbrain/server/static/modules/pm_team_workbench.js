/**
 * ProjectBrain v3.3 — PM Team Management Workbench (`pm_team_workbench.js`)
 *
 * Implements the ODC Hierarchical IAM & PM Delegation UI (Spec §3.3, Plan GES-31):
 * - Assignable Role Preset cards (`GET /pm/team/presets`) with capabilities and
 *   effective project quota ceiling, 1-click to prefill Create Team User.
 * - Team Directory (`GET /pm/team/users`, `POST /pm/team/users`,
 *   `PATCH /pm/team/users/{u}`, status toggle, reset password, and prominent
 *   1-Click Offboarding Kill Switch returning revocation counts).
 * - Scoped Key Provisioning drawer (`GET/POST /pm/team/users/{u}/keys`,
 *   `DELETE /pm/team/users/{u}/keys/{id}`) with prefix-only listing and a
 *   copy-once plaintext reveal for newly issued PAT/Gateway keys.
 * - Project Usage & Team Audit tab (`GET /pm/team/usage`,
 *   `GET /pm/team/audit-logs`) summarizing token consumption by member/model
 *   and recent scoped project audit events.
 *
 * All dynamic values pass through `PBWorkbench.escapeHTML`; zero inline event
 * handlers are emitted (delegated listeners + `data-*` attributes only).
 */

import { PBWorkbench } from './workbench_bridge.js';
import { subscribeLocale } from './i18n.js';

const STYLE_ID = 'ges-pmt-styles';
const MODAL_ID = 'ges-pmt-action-modal';
const KEYS_DRAWER_ID = 'ges-pmt-keys-drawer';
const JSON_HEADERS = { 'Content-Type': 'application/json' };
const esc = (v) => PBWorkbench.escapeHTML(v);

const FALLBACK_PRESETS = ['tech_lead', 'dev_fe', 'dev_be', 'developer', 'ba', 'qc', 'trainee'];
const PRESET_META = {
    tech_lead: {
        en: 'Tech Lead',
        vi: 'Trưởng nhóm Kỹ thuật (Tech Lead)',
        descEn: 'Architecture review, code sync, doc approval, and full dev MCP tools.',
        descVi: 'Duyệt kiến trúc/tài liệu, đồng bộ đồ thị mã nguồn và dùng đầy đủ công cụ MCP kỹ thuật.',
        icon: 'fa-code-branch'
    },
    dev_fe: {
        en: 'Frontend Developer',
        vi: 'Lập trình viên Frontend (FE)',
        descEn: 'UI/API docs lookup, CodeGraph search, and frontend-focused MCP tools.',
        descVi: 'Tra cứu tài liệu UI/API, phân tích mã nguồn và gọi công cụ MCP cho Frontend.',
        icon: 'fa-code'
    },
    dev_be: {
        en: 'Backend Developer',
        vi: 'Lập trình viên Backend (BE)',
        descEn: 'API contracts, DB/service impact analysis, and backend MCP tools.',
        descVi: 'Đọc đặc tả API, phân tích ảnh hưởng hệ thống/DB và gọi công cụ MCP cho Backend.',
        icon: 'fa-server'
    },
    ba: {
        en: 'Business Analyst (BA)',
        vi: 'Chuyên viên Phân tích (BA)',
        descEn: 'Author specs, export RTM traceability, and read-only CodeGraph context.',
        descVi: 'Soạn thảo đặc tả, xuất ma trận RTM và tra cứu đồ thị mã nguồn ở chế độ đọc.',
        icon: 'fa-diagram-project'
    },
    developer: {
        en: 'Developer',
        vi: 'Lập trình viên (Developer)',
        descEn: 'General code search, doc updates, and standard development MCP tools.',
        descVi: 'Tìm kiếm mã nguồn, cập nhật tài liệu và dùng bộ công cụ MCP lập trình tiêu chuẩn.',
        icon: 'fa-laptop-code'
    },
    qc: {
        en: 'QC / QA Engineer',
        vi: 'Kiểm thử viên (QC / QA)',
        descEn: 'Test cases, UAT authoring, evidence indexing, and QA/RCA MCP tools.',
        descVi: 'Tạo testcase, kiểm thử UAT, quản lý bằng chứng lỗi và dùng công cụ MCP kiểm thử.',
        icon: 'fa-vial-circle-check'
    },
    trainee: {
        en: 'Trainee / Intern',
        vi: 'Thực tập sinh (Trainee)',
        descEn: 'Read-only access to approved docs and safe onboarding MCP lookup.',
        descVi: 'Chỉ đọc tài liệu đã duyệt và tra cứu onboarding an toàn, không có quyền ghi.',
        icon: 'fa-graduation-cap'
    },
    admin: {
        en: 'Admin',
        vi: 'Quản trị viên (Admin)',
        descEn: 'Full system, Gateway, IAM, and MCP control across all projects.',
        descVi: 'Toàn quyền quản trị hệ thống, Gateway, phân quyền và công cụ MCP.',
        icon: 'fa-user-shield'
    },
    pm: {
        en: 'Project Manager (PM)',
        vi: 'Quản lý dự án (PM)',
        descEn: 'Manage team members, release gates, usage stats, and project MCP access.',
        descVi: 'Quản lý thành viên dự án, cổng phát hành, thống kê token và quyền MCP.',
        icon: 'fa-clipboard-list'
    },
    auditor: {
        en: 'Auditor',
        vi: 'Kiểm toán viên (Auditor)',
        descEn: 'Read-only audit logs, DLP alerts, and access matrix (MCP disabled).',
        descVi: 'Chỉ đọc nhật ký kiểm toán, cảnh báo DLP và ma trận quyền (đã tắt MCP).',
        icon: 'fa-scale-balanced'
    },
    client: {
        en: 'Client',
        vi: 'Khách hàng (Client)',
        descEn: 'Client portal deliverables and UAT sign-off (MCP disabled).',
        descVi: 'Xem tài liệu bàn giao trên cổng khách hàng và ký nghiệm thu UAT (đã tắt MCP).',
        icon: 'fa-building-user'
    }
};
const PM_PERM_GROUP_ORDER = [
    'knowledge_docs',
    'download_export',
    'pm_ba_qc',
    'code_mcp',
    'llm_gateway',
    'team_iam',
    'audit_security',
    'workflow_automation'
];
const PM_PERM_GROUP_DEFAULT_LABELS = {
    knowledge_docs: 'Knowledge & Documents / Tri thức & Tài liệu',
    download_export: 'Download & Export / Tải xuống & Xuất dữ liệu',
    pm_ba_qc: 'PM / BA / QC Workflows / Quy trình PM, BA & QC',
    code_mcp: 'Code Sync & MCP / Đồng bộ mã & MCP',
    llm_gateway: 'LLM Gateway & Copilot / Cổng LLM & Copilot',
    team_iam: 'Team & IAM / Quản lý nhóm & Phân quyền',
    audit_security: 'Audit & Security / Kiểm toán & Bảo mật',
    workflow_automation: 'Workflow Automation & Clients / Tự động hóa Quy trình & Client',
    other: 'Other / Khác'
};
const PM_PERM_GROUP_FALLBACK = {
    doc: 'knowledge_docs',
    docs: 'knowledge_docs',
    req: 'knowledge_docs',
    rtm: 'knowledge_docs',
    kb: 'code_mcp',
    memory: 'knowledge_docs',
    onboarding: 'knowledge_docs',
    learning: 'pm_ba_qc',
    portal: 'team_iam',
    export: 'download_export',
    copilot: 'llm_gateway',
    release: 'pm_ba_qc',
    uat: 'pm_ba_qc',
    tracker: 'pm_ba_qc',
    qa: 'pm_ba_qc',
    adr: 'pm_ba_qc',
    contract: 'pm_ba_qc',
    code: 'code_mcp',
    graph: 'code_mcp',
    mcp: 'code_mcp',
    tool: 'code_mcp',
    llm: 'llm_gateway',
    gateway: 'llm_gateway',
    model: 'llm_gateway',
    chat: 'llm_gateway',
    iam: 'team_iam',
    team: 'team_iam',
    user: 'team_iam',
    audit: 'audit_security',
    dlp: 'audit_security',
    usage: 'audit_security',
    security: 'audit_security',
    workflow: 'workflow_automation'
};
const PM_ADMIN_ONLY_CAPS = new Set([
    'iam:admin',
    'gateway:admin',
    'iam:manage_team',
    'iam:read',
    'portal:only',
    'audit:read_global',
    'audit:read',
    'audit:read_project',
    'dlp:read',
    'dlp:read_project',
    'usage:read',
    'usage:read_project',
    'workflow:manage_clients',
    'workflow:approve_high_risk'
]);
const PM_FALLBACK_PERMISSION_CATALOG = [
    ['doc:read', 'knowledge_docs', 'Read documents'],
    ['doc:read_approved', 'knowledge_docs', 'Read approved documents'],
    ['doc:write', 'knowledge_docs', 'Write documents'],
    ['doc:comment', 'knowledge_docs', 'Comment on documents'],
    ['doc:approve', 'knowledge_docs', 'Approve documents'],
    ['doc:baseline', 'knowledge_docs', 'Baseline documents'],
    ['onboarding:read', 'knowledge_docs', 'Read onboarding hub'],
    ['docs:import_server', 'knowledge_docs', 'Import server docs'],
    ['docs:manage_folders', 'knowledge_docs', 'Manage document folders'],
    ['export:download', 'download_export', 'Download/export artifacts'],
    ['rtm:export', 'download_export', 'Export RTM'],
    ['req:write', 'pm_ba_qc', 'Write requirements'],
    ['copilot:publish', 'pm_ba_qc', 'Publish copilot answers'],
    ['qa:run', 'pm_ba_qc', 'Run QA suites'],
    ['qa:etl', 'pm_ba_qc', 'Run QA ETL checks'],
    ['qa:oracle', 'pm_ba_qc', 'Run QA oracle checks'],
    ['qa:rca', 'pm_ba_qc', 'Run QA root-cause analysis'],
    ['uat:write', 'pm_ba_qc', 'Author UAT cases'],
    ['uat:signoff', 'pm_ba_qc', 'Sign off UAT'],
    ['uat:client_signoff', 'pm_ba_qc', 'Client UAT sign-off'],
    ['release:gate', 'pm_ba_qc', 'Run release gate'],
    ['release:waive', 'pm_ba_qc', 'Waive release gate'],
    ['adr:approve', 'pm_ba_qc', 'Approve ADRs'],
    ['contract:approve', 'pm_ba_qc', 'Approve contracts'],
    ['learning:approve', 'pm_ba_qc', 'Approve learning feedback'],
    ['learning:submit_feedback', 'pm_ba_qc', 'Submit learning feedback'],
    ['tracker:sync', 'pm_ba_qc', 'Sync issue tracker'],
    ['tracker:push', 'pm_ba_qc', 'Push to issue tracker'],
    ['code:sync', 'code_mcp', 'Sync code graph'],
    ['kb:build', 'code_mcp', 'Build knowledge base'],
    ['graph:build', 'code_mcp', 'Browse server & build CodeGraph'],
    ['copilot:ask', 'llm_gateway', 'Ask PM copilot / LLM'],
    ['workflow:design', 'workflow_automation', 'Design workflows'],
    ['workflow:run', 'workflow_automation', 'Run workflows'],
    ['workflow:manage_clients', 'workflow_automation', 'Manage workflow clients'],
    ['workflow:approve_high_risk', 'workflow_automation', 'Approve high-risk workflow gates']
].map(([id, group, description]) => ({ id, group, label: id, description, admin_only: PM_ADMIN_ONLY_CAPS.has(id) }));

const TR = {
    en: {
        title: 'Team & MCP Management',
        subtitle: 'Add members in 1 step, share an instant CodeVista setup kit, and manage project MCP permissions.',
        tabPresets: 'Roles & MCP',
        tabDirectory: 'Team Members',
        tabMemberships: 'Project Memberships',
        tabUsageAudit: 'Usage & Audit',
        tabLive: 'Live Sessions',
        memHeading: 'Project Access Memberships (Cross-Project Sharing)',
        memHint: 'Grant, update, or revoke scoped project access for any member. Cross-project shares default to KB Reader (Docs + Graph + MCP read-only).',
        memProjectLabel: 'Target project',
        memProjectPlaceholder: 'e.g. child-alpha',
        memLoadBtn: 'Load Memberships',
        memGrantTitle: 'Share / Update Project Membership',
        memUsernameLabel: 'Username',
        memUsernamePlaceholder: 'e.g. dev.user',
        memRoleLabel: 'Membership Role',
        memGrantBtn: 'Save Membership',
        memColUser: 'User',
        memColPreset: 'Account Preset',
        memColRole: 'Project Access Role',
        memColGranted: 'Granted By / Updated',
        memColActions: 'Actions',
        memRevokeBtn: 'Revoke',
        memEmpty: 'No project memberships recorded for this project yet.',
        memSelectProject: 'Select or enter a project ID to view and manage project memberships.',
        memSaved: 'Project membership updated for {username} ({role}).',
        memRevoked: 'Revoked project membership for {username}.',
        memRoleLead: 'Sub-project Lead (Lead)',
        memRoleLeadDesc: 'Full project Docs, Graph, Team memberships inside this project (still jailed to project workspace).',
        memRoleMember: 'Core Member (Member)',
        memRoleMemberDesc: 'Inherits account preset & custom capabilities within this project.',
        memRoleKbReader: 'KB Reader: Docs + Graph + MCP (Recommended)',
        memRoleKbReaderDesc: 'Read-only Docs, Graph Explorer & 12 investigate/estimate MCP tools (intersected with own allowed_tools).',
        memRoleDocReader: 'Doc Reader: Docs only (Doc Reader)',
        memRoleDocReaderDesc: 'Read-only Docs & Docs-only Copilot/MCP. Hides CodeGraph and all write/server-disk controls.',
        memCrossProjectTag: 'Cross-project',
        memRestrictedTitle: 'Team Management Restricted on This Project',
        memRestrictedKb: 'Your membership on project "{project}" is read-only KB Reader (Docs + Graph). Team management and membership editing are disabled.',
        memRestrictedDoc: 'Your membership on project "{project}" is read-only Doc Reader (Docs only). Team management and membership editing are disabled.',
        memProtectedRow: 'Managed by Admin or cannot modify self.',
        memNeedUsername: 'Enter a username to grant or update membership.',
        memNeedProject: 'Enter a target project ID first.',
        memColScopeLabel: 'Memberships:',
        project: 'Project',
        loading: 'Loading...',
        refresh: 'Refresh',
        cancel: 'Cancel',
        close: 'Close',
        create: 'Create',
        save: 'Save',
        error: 'An unexpected error occurred.',
        empty: 'No items found.',
        presetsHeading: 'Assignable Role Presets',
        presetsHint: 'Click a preset card to open the Create Team User modal prefilled with that role.',
        presetsProject: 'Project ceiling lookup',
        loadPresets: 'Load Presets',
        policyCeiling: 'Effective Project Quota Ceiling',
        unlimited: 'Unlimited',
        allowedModels: 'Allowed models',
        maxRpm: 'Max RPM',
        maxTpm: 'Max TPM',
        maxDaily: 'Max daily tokens',
        maxConcurrent: 'Max concurrent requests',
        maxQueuedRequests: 'Max queued requests',
        minRequestIntervalMs: 'Min request interval (ms)',
        maxKeyTtl: 'Max key TTL (days)',
        noPolicy: 'Select a project to view its effective quota ceiling.',
        capabilities: 'Capabilities',
        llmEnabled: 'LLM enabled',
        llmDisabled: 'LLM disabled',
        baseRole: 'Base role',
        presetCardHint: 'Click to create a user with this preset',
        filterProject: 'Filter by project',
        filterStatus: 'Status',
        filterPreset: 'Role preset',
        all: 'All',
        yes: 'Yes',
        no: 'No',
        statusActive: 'Active',
        statusSuspended: 'Suspended',
        statusDisabled: 'Disabled',
        createUser: 'Add Member',
        colUsername: 'Username',
        colNameEmail: 'Name / Email',
        colPreset: 'Preset',
        colStatus: 'Status',
        colProjects: 'Projects',
        colQuota: 'LLM Quota',
        colActions: 'Actions',
        noUsers: 'No team users match the current filters.',
        primary: 'primary',
        externalProjects: 'external project(s)',
        rpm: 'RPM',
        tpm: 'TPM',
        daily: 'Daily tokens',
        concurrent: 'Concurrent',
        models: 'Models',
        notSet: '—',
        editUser: 'Edit / Quota',
        suspend: 'Suspend',
        activate: 'Activate',
        reactivateAdmin: 'Reactivate (Admin)',
        resetPassword: 'Reset Password',
        keys: 'Keys',
        permissions: 'Custom Permissions & MCP',
        permissionsTitle: 'Per-User Permissions & MCP',
        permissionsHint: 'Toggle individual non-admin permissions for this team member. Changes override the role preset defaults.',
        permissionsRoleDefault: 'Role Default',
        permissionsCustomized: 'Customized',
        permissionsAdded: 'added',
        permissionsRemoved: 'removed',
        permissionsSave: 'Save Custom Permissions',
        permissionsReset: 'Reset to Role Default',
        permissionsSaved: 'Custom permissions saved.',
        permissionsResetDone: 'Custom permissions reset to role default.',
        permissionsNoItems: 'No configurable permissions available.',
        permissionsRole: 'Role preset',
        webPermissionsHeading: 'Web & API Permissions',
        mcpHeading: 'MCP Tools for CodeVista',
        mcpHint: 'Select the MCP tools this user may call from CodeVista clients. Changes override the role preset defaults.',
        mcpBadgeAll: 'MCP: All (*)',
        mcpBadgeNone: 'MCP: Disabled',
        mcpBadgeCount: 'MCP: {count} tools',
        mcpSelectAll: 'All *',
        mcpReadOnly: 'Read-only',
        mcpClear: 'Disable MCP',
        mcpAccessRead: 'Read',
        mcpAccessWrite: 'Write',
        mcpAccessAdmin: 'Admin',
        mcpCustomized: 'MCP Customized',
        mcpDefault: 'MCP Role Default',
        mcpEmpty: 'No MCP tools in catalog.',
        permissionsResetMcp: 'Reset MCP to Role Default',
        permissionsResetMcpDone: 'MCP tools reset to role default.',
        customRole: 'Custom',
        systemRole: 'System',
        creatableByPm: 'PM-creatable',
        offboardBtn: 'Offboard (Kill Switch)',
        offboarded: 'Offboarded',
        usageAuditHeading: 'Project Usage & Team Audit',
        usageProject: 'Project ID',
        days: 'Days',
        auditLimit: 'Audit limit',
        apply: 'Load Usage & Audit',
        usageSummary: 'Token Consumption Summary',
        totalTokens: 'Total tokens',
        requests: 'Requests',
        blockedDlp: 'Blocked DLP',
        errors: 'Errors',
        promptTokens: 'Prompt tokens',
        completionTokens: 'Completion tokens',
        byMember: 'Consumption by Member',
        byModel: 'Top Models',
        noUsage: 'No usage recorded for this project in the selected period.',
        noAudit: 'No audit events found for this project.',
        auditEvents: 'Recent Project Audit Events',
        colTime: 'Time',
        colSource: 'Source',
        colActor: 'Actor',
        colEvent: 'Event / Endpoint',
        colTarget: 'Target / Model',
        colStatusCol: 'Status',
        colTokens: 'Tokens',
        colDetails: 'Details',
        sourceGateway: 'Gateway',
        sourceAuth: 'Auth',
        selectProjectFirst: 'Enter a project ID to load usage and audit events.',
        createTitle: 'Add Team Member',
        username: 'Username',
        nameOrEmail: 'Display name / Email',
        nameOrEmailPlaceholder: 'e.g. Jane Doe <jane@company.com>',
        roleAndMcp: 'Role & CodeVista MCP Kit',
        tempPassword: 'Temporary password',
        generatePassword: 'Generate',
        showPassword: 'Show',
        hidePassword: 'Hide',
        password: 'Password',
        displayName: 'Display name',
        email: 'Email (optional, separate)',
        allowedProjects: 'Allowed projects (comma separated)',
        allowedProjectsHint: 'Must be a subset of your managed projects.',
        rolePreset: 'Role preset',
        advancedSectionSummary: 'Quotas, Anti-Spam Limits & Advanced MCP (optional)',
        advancedCustomMcpHint: 'Only override if this member needs different MCP tools from the selected role template.',
        quotaLimits: 'LLM Quota Limits (within project ceiling)',
        issuePat: 'Generate CodeVista connection token now',
        patTtl: 'PAT TTL (days, optional)',
        patTtlHint: 'Leave blank to inherit the project default/maximum.',
        allowedModelsHint: 'Optional comma-separated model aliases.',
        createSubmit: 'Create Member & Token',
        createHint: 'Fill in 4 quick fields to create the account and get a ready-to-send CodeVista setup kit.',
        handoverTitle: 'Send to New Member — Set up CodeVista in 30 Seconds',
        handoverWarning: 'Shown ONCE. Send these credentials and config securely to the new team member right now.',
        handoverCredsTitle: '1. Account Credentials & Token',
        handoverCodevistaTitle: '2. Ready-to-copy codevista.json',
        handoverCliTitle: '3. Quick CLI Commands',
        handoverCopyCreds: 'Copy Credentials',
        handoverCopyJson: 'Copy JSON',
        handoverCopyCli: 'Copy CLI',
        handoverCopyAll: 'Copy All',
        handoverTokenLabel: 'Connection Token (pb_pat_*)',
        handoverSaveHint: 'Save into ~/.config/codevista/codevista.json (or project root), then run the CLI commands below.',
        handoverTempPwNote: 'Ask the member to change this temporary password after first login.',
        editTitle: 'Edit User / Quota',
        editSubmit: 'Save Changes',
        resetTitle: 'Reset Password',
        newPassword: 'New password (min 8 characters)',
        confirmPassword: 'Confirm new password',
        revokeSessions: 'Revoke active sessions and OAuth refresh tokens',
        resetSubmit: 'Reset Password',
        offboardTitle: '1-Click Offboarding Kill Switch',
        offboardWarning: 'This permanently disables the account and immediately revokes all sessions, API keys, gateway keys, refresh tokens, OAuth codes, device codes, and in-flight streams.',
        offboardReason: 'Reason (optional)',
        offboardConfirm: 'Confirm 1-Click Offboard',
        offboardResultTitle: 'Offboarding Complete',
        offboardSuccess: 'User offboarded and all credentials revoked.',
        revokeSessionsCount: 'Sessions revoked',
        apiKeysRevoked: 'API keys revoked',
        refreshTokensRevoked: 'Refresh tokens revoked',
        gatewayKeysRevoked: 'Gateway keys revoked',
        oauthCodesInvalidated: 'OAuth codes invalidated',
        deviceCodesDenied: 'Device codes denied',
        streamsCancelled: 'Active streams cancelled',
        keysTitle: 'Scoped Key Provisioning',
        keyType: 'Key type',
        keyTypePat: 'Personal Access Token (pb_pat_*)',
        keyTypeGw: 'Gateway Key (pb_gw_*)',
        projectId: 'Project ID',
        ttlDays: 'TTL (days)',
        keyName: 'Key name',
        issueKey: 'Issue Scoped Key',
        keysList: 'Issued Keys',
        keyPrefix: 'Prefix',
        keyTypeCol: 'Type',
        keyProject: 'Project / Scope',
        keyCreated: 'Created',
        keyExpires: 'Expires',
        keyLastUsed: 'Last used',
        keyStatus: 'Status',
        keyActive: 'Active',
        keyRevoked: 'Revoked',
        keyExpired: 'Expired',
        revokeKey: 'Revoke',
        noKeys: 'No keys have been issued for this user.',
        prefixOnlyNote: 'Only key prefixes and metadata are listed. Plaintext keys are never stored or shown again.',
        copyOnceWarning: 'Copy this key now. It is shown ONCE and cannot be recovered later.',
        createdUserSecretTitle: 'Team User Created — Initial PAT',
        secretShownOnce: 'The plaintext credential is displayed only once. Store it securely now.',
        copied: 'Copied to clipboard.',
        copyFailed: 'Could not copy automatically. Select and copy the key manually.',
        copyKey: 'Copy Key',
        validationPasswordMin: 'Password must be at least 8 characters.',
        validationPasswordMatch: 'Passwords do not match.',
        validationProjectsRequired: 'Enter at least one allowed project.',
        validationUsernameRequired: 'Username is required.',
        validationNumber: 'Quota and TTL fields must be non-negative integers.',
        validationTtl: 'TTL days must be a positive integer.',
        errorGeneric: 'Request failed.',
        accessDenied: 'Access denied for the requested resource.',
        seedUnlockTitle: 'Unlock ODC Administration',
        seedUnlockBody: 'This admin account is still using the Day-0 default seed token. ODC security mode locks Team Management, AI Gateway, and Roles & MCP until you rotate to a new secure token.',
        seedUnlockDetailLabel: 'Server detail:',
        seedUnlockCta: 'Rotate Admin Token & Unlock Now',
        seedUnlockBusy: 'Rotating token...',
        defaultKeyName: 'pm-issued',
        keyAlias: 'Alias',
        keyNameLabel: 'Name',
        never: 'Never',
        keyDismiss: 'Dismiss',
        offboardResultClose: 'Done',
        liveHeading: 'Live Concurrent Calls',
        liveHint: 'Monitor active and queued gateway calls for the selected project.',
        liveAutoRefresh: 'Auto-refresh',
        liveOff: 'Off',
        liveUpdated: 'Updated',
        liveActiveCalls: 'Active calls',
        liveQueuedCalls: 'Queued calls',
        liveActiveUsers: 'Active users',
        liveSpamBlocked: 'Spam blocked 429',
        livePerUserHeading: 'Per-User Concurrent Counts',
        liveCallsHeading: 'Live Calls',
        liveRole: 'Role',
        liveActiveLimit: 'Active / Limit',
        liveQueuedLimit: 'Queued / Limit',
        liveInFlight: 'In-flight',
        liveMinInterval: 'Min interval (ms)',
        liveClientTypes: 'Client types',
        liveSpam: 'Spam 429',
        liveNoUsers: 'No active or queued users for this project.',
        liveNoCalls: 'No live calls right now.',
        liveColRequestId: 'Request ID',
        liveColModel: 'Model',
        liveColClientDevice: 'Client / Device',
        liveColState: 'State',
        liveColElapsedWait: 'Elapsed / Wait (ms)',
        liveColStream: 'Stream',
        liveElapsed: 'Elapsed',
        liveWait: 'Wait',
        liveCancelled: 'Live call cancelled.',
        globalAuthPolicyLink: 'Global Auth Policy →',
        customBadge: 'Custom (+{added}/-{removed})',
        customBadgeTooltip: 'Customized overrides — Added: {added} · Removed: {removed}',
        capsDiffBadge: '+{added} / -{removed} custom',
        capsResetToDefault: 'Reset to Role Default',
        inlineCapsHeading: 'Per-User Custom Capability Overrides',
        inlineCapsHint: 'Default capabilities for the selected role are auto-checked. Toggle items to customize overrides for this user.',
        inlineCapsSummary: 'Capabilities ({count} selected)',
        inlineCapsPmLockNotice: 'Capabilities you do not personally hold (or Admin-only permissions) are locked to prevent privilege escalation.',
        capLockedAdminOnly: 'Admin-only capability — PM cannot grant or override.',
        capLockedNotHeld: 'Locked: you do not hold this capability and cannot grant it.',
        capAdminTag: 'Admin',
        legacyRolesHeading: 'Legacy Roles (Read-Only Reference)',
        legacyRolesLabel: 'Legacy Roles',
        legacyBadge: 'Legacy',
        legacyRolesHint: 'Retained for backwards compatibility (e.g. client portal accounts). Isolated from MCP & LLM.',
        rolePresetCreate: 'Create Role',
        rolePresetResetDefaults: 'Reset Defaults',
        rolePresetEdit: 'Edit',
        rolePresetDelete: 'Delete',
        roleModalCreateTitle: 'Create Custom Role Preset',
        roleModalEditTitle: 'Edit Role Preset',
        roleIdLabel: 'Role ID (slug)',
        roleDisplayNameLabel: 'Display Name',
        roleDescLabel: 'Description',
        roleBaseLabel: 'Base Role',
        roleDefaultRouteLabel: 'Default Route',
        roleCreatableByPmLabel: 'PM can create / assign users with this role',
        roleLlmEnabledLabel: 'Enable LLM Gateway access',
        roleSaved: 'Role preset saved.',
        roleDeleted: 'Custom role deleted.',
        roleDeleteConfirm: 'Delete custom role "{id}"? This cannot be undone.',
        roleResetConfirm: 'Reset all 10 system default roles back to seed defaults?',
        roleResetDone: 'System default roles restored.',
        roleIdRequired: 'Role ID must match ^[a-z][a-z0-9_-]{1,31}$.',
        roleDisplayNameRequired: 'Display name is required.',
        rolePreviewCaps: 'Default capabilities',
        roleLegacyNote: 'Legacy isolated role: MCP tools and LLM access remain disabled.'
    },
    vi: {
        title: 'Quản lý Đội ngũ & MCP',
        subtitle: 'Thêm thành viên nhanh, tạo sẵn Bộ cài đặt CodeVista và phân quyền công cụ MCP theo dự án.',
        tabPresets: 'Bộ Vai trò & MCP',
        tabDirectory: 'Thành viên Dự án',
        tabMemberships: 'Phân quyền Dự án',
        tabUsageAudit: 'Thống kê & Nhật ký',
        tabLive: 'Phiên đang chạy (Live)',
        memHeading: 'Phân quyền truy cập Dự án (Project Memberships)',
        memHint: 'Cấp, cập nhật hoặc thu hồi quyền truy cập theo từng dự án con. Mặc định khi chia sẻ chéo dự án là Chỉ đọc KB (Docs + Graph + MCP).',
        memProjectLabel: 'Dự án mục tiêu',
        memProjectPlaceholder: 'vd: child-alpha',
        memLoadBtn: 'Tải danh sách quyền',
        memGrantTitle: 'Chia sẻ / Cập nhật quyền truy cập Dự án',
        memUsernameLabel: 'Tên đăng nhập (Username)',
        memUsernamePlaceholder: 'vd: dev.user',
        memRoleLabel: 'Vai trò truy cập dự án',
        memGrantBtn: 'Cấp / Cập nhật quyền',
        memColUser: 'Người dùng',
        memColPreset: 'Vai trò tài khoản',
        memColRole: 'Quyền trên dự án',
        memColGranted: 'Người cấp / Cập nhật',
        memColActions: 'Thao tác',
        memRevokeBtn: 'Thu hồi',
        memEmpty: 'Chưa có thành viên nào được phân quyền trên dự án này.',
        memSelectProject: 'Chọn hoặc nhập mã dự án để xem và quản lý phân quyền truy cập.',
        memSaved: 'Đã cập nhật quyền dự án cho {username} ({role}).',
        memRevoked: 'Đã thu hồi quyền dự án của {username}.',
        memRoleLead: 'Trưởng dự án con (Lead)',
        memRoleLeadDesc: 'Toàn quyền Docs, Graph và phân quyền trong dự án con này (vẫn bị giới hạn trong workspace của dự án).',
        memRoleMember: 'Thành viên chính (Member)',
        memRoleMemberDesc: 'Kế thừa vai trò và quyền tùy chỉnh của tài khoản trong dự án này.',
        memRoleKbReader: 'Chỉ đọc KB: Docs + Graph + MCP (KB Reader)',
        memRoleKbReaderDesc: 'Mặc định khi chia sẻ chéo: chỉ đọc Docs, Graph Explorer và MCP investigate/estimate (giao với allowed_tools).',
        memRoleDocReader: 'Chỉ đọc Tài liệu: Docs only (Doc Reader)',
        memRoleDocReaderDesc: 'Chỉ đọc Docs và Copilot/MCP Docs-only. Ẩn CodeGraph và toàn bộ nút ghi / server disk.',
        memCrossProjectTag: 'Chia sẻ chéo',
        memRestrictedTitle: 'Không có quyền quản lý đội ngũ trên dự án này',
        memRestrictedKb: 'Bạn đang có quyền Chỉ đọc KB (Docs + Graph) trên dự án "{project}" nên không thể xem hoặc chỉnh sửa thành viên / phân quyền.',
        memRestrictedDoc: 'Bạn đang có quyền Chỉ đọc Tài liệu trên dự án "{project}" nên không thể xem hoặc chỉnh sửa thành viên / phân quyền.',
        memProtectedRow: 'Chỉ Admin quản lý hoặc không thể tự chỉnh sửa chính mình.',
        memNeedUsername: 'Vui lòng nhập username cần cấp hoặc cập nhật quyền.',
        memNeedProject: 'Vui lòng nhập mã dự án mục tiêu.',
        memColScopeLabel: 'Quyền dự án:',
        project: 'Dự án',
        loading: 'Đang tải...',
        refresh: 'Làm mới',
        cancel: 'Hủy',
        close: 'Đóng',
        create: 'Tạo',
        save: 'Lưu',
        error: 'Đã xảy ra lỗi không mong muốn.',
        empty: 'Không có mục nào.',
        presetsHeading: 'Bộ Vai trò & Công cụ MCP có sẵn',
        presetsHint: 'Bấm vào một thẻ vai trò bên dưới để mở hộp thoại Thêm thành viên với quyền MCP đã được cấu hình sẵn.',
        presetsProject: 'Tra cứu hạn mức dự án',
        loadPresets: 'Tải mẫu vai trò',
        policyCeiling: 'Hạn mức dự án hiệu lực',
        unlimited: 'Không giới hạn',
        allowedModels: 'Mô hình được phép',
        maxRpm: 'RPM tối đa',
        maxTpm: 'TPM tối đa',
        maxDaily: 'Token tối đa/ngày',
        maxConcurrent: 'Yêu cầu đồng thời tối đa',
        maxQueuedRequests: 'Số yêu cầu xếp hàng tối đa',
        minRequestIntervalMs: 'Khoảng cách yêu cầu tối thiểu (ms)',
        maxKeyTtl: 'TTL khóa tối đa (ngày)',
        noPolicy: 'Chọn dự án để xem hạn mức hiệu lực.',
        capabilities: 'Quyền năng',
        llmEnabled: 'Bật LLM',
        llmDisabled: 'Tắt LLM',
        baseRole: 'Vai trò gốc',
        presetCardHint: 'Nhấn để tạo người dùng với mẫu này',
        filterProject: 'Lọc theo dự án',
        filterStatus: 'Trạng thái',
        filterPreset: 'Mẫu vai trò',
        all: 'Tất cả',
        yes: 'Có',
        no: 'Không',
        statusActive: 'Đang hoạt động',
        statusSuspended: 'Tạm khóa',
        statusDisabled: 'Đã vô hiệu',
        createUser: 'Thêm thành viên',
        colUsername: 'Tên đăng nhập',
        colNameEmail: 'Tên / Email',
        colPreset: 'Vai trò',
        colStatus: 'Trạng thái',
        colProjects: 'Dự án',
        colQuota: 'Hạn mức AI',
        colActions: 'Thao tác',
        noUsers: 'Không có người dùng nào khớp bộ lọc.',
        primary: 'chính',
        externalProjects: 'dự án bên ngoài',
        rpm: 'RPM',
        tpm: 'TPM',
        daily: 'Token/ngày',
        concurrent: 'Đồng thời',
        models: 'Mô hình',
        notSet: '—',
        editUser: 'Sửa / Hạn mức',
        suspend: 'Tạm khóa',
        activate: 'Kích hoạt',
        reactivateAdmin: 'Kích hoạt lại (Admin)',
        resetPassword: 'Đặt lại mật khẩu',
        keys: 'API Keys',
        permissions: 'Quyền riêng & MCP',
        permissionsTitle: 'Quyền riêng & MCP theo người dùng',
        permissionsHint: 'Bật/tắt từng quyền không dành cho quản trị cho thành viên này. Thay đổi sẽ ghi đè mặc định của vai trò.',
        permissionsRoleDefault: 'Mặc định vai trò',
        permissionsCustomized: 'Đã tùy chỉnh',
        permissionsAdded: 'đã thêm',
        permissionsRemoved: 'đã gỡ',
        permissionsSave: 'Lưu quyền riêng',
        permissionsReset: 'Đặt lại về mặc định vai trò',
        permissionsSaved: 'Đã lưu quyền riêng.',
        permissionsResetDone: 'Đã đặt lại quyền riêng về mặc định vai trò.',
        permissionsNoItems: 'Không có quyền nào có thể cấu hình.',
        permissionsRole: 'Vai trò mẫu',
        webPermissionsHeading: 'Quyền Web & API',
        mcpHeading: 'Công cụ MCP cho CodeVista',
        mcpHint: 'Chọn công cụ MCP thành viên này được phép gọi từ CodeVista. Thay đổi sẽ ghi đè mặc định của vai trò.',
        mcpBadgeAll: 'MCP: Toàn quyền (*)',
        mcpBadgeNone: 'MCP: Đã tắt',
        mcpBadgeCount: 'MCP: {count} công cụ',
        mcpSelectAll: 'Tất cả *',
        mcpReadOnly: 'Chỉ đọc',
        mcpClear: 'Tắt MCP',
        mcpAccessRead: 'Đọc',
        mcpAccessWrite: 'Ghi',
        mcpAccessAdmin: 'Admin',
        mcpCustomized: 'MCP tùy chỉnh',
        mcpDefault: 'MCP mặc định vai trò',
        mcpEmpty: 'Chưa có công cụ MCP trong danh mục.',
        permissionsResetMcp: 'Đặt lại MCP về mặc định vai trò',
        permissionsResetMcpDone: 'Đã đặt lại công cụ MCP về mặc định vai trò.',
        customRole: 'Tùy chỉnh',
        systemRole: 'Hệ thống',
        creatableByPm: 'PM có thể tạo',
        offboardBtn: 'Cho nghỉ việc (Kill Switch)',
        offboarded: 'Đã cho nghỉ việc',
        usageAuditHeading: 'Sử dụng dự án & Kiểm toán đội',
        usageProject: 'Mã dự án',
        days: 'Số ngày',
        auditLimit: 'Giới hạn kiểm toán',
        apply: 'Tải sử dụng & kiểm toán',
        usageSummary: 'Tóm tắt tiêu thụ token',
        totalTokens: 'Tổng token',
        requests: 'Yêu cầu',
        blockedDlp: 'Chặn DLP',
        errors: 'Lỗi',
        promptTokens: 'Token prompt',
        completionTokens: 'Token completion',
        byMember: 'Tiêu thụ theo thành viên',
        byModel: 'Mô hình hàng đầu',
        noUsage: 'Không có dữ liệu sử dụng cho dự án này trong khoảng thời gian đã chọn.',
        noAudit: 'Không tìm thấy sự kiện kiểm toán cho dự án này.',
        auditEvents: 'Sự kiện kiểm toán gần đây của dự án',
        colTime: 'Thời gian',
        colSource: 'Nguồn',
        colActor: 'Người thực hiện',
        colEvent: 'Sự kiện / Endpoint',
        colTarget: 'Đối tượng / Mô hình',
        colStatusCol: 'Trạng thái',
        colTokens: 'Token',
        colDetails: 'Chi tiết',
        sourceGateway: 'Gateway',
        sourceAuth: 'Auth',
        selectProjectFirst: 'Nhập mã dự án để tải dữ liệu sử dụng và kiểm toán.',
        createTitle: 'Thêm thành viên mới',
        username: 'Tên đăng nhập (Username)',
        nameOrEmail: 'Họ tên hiển thị / Email',
        nameOrEmailPlaceholder: 'VD: Nguyễn Văn A <a.nguyen@congty.vn>',
        roleAndMcp: 'Vai trò & Bộ MCP cho CodeVista',
        tempPassword: 'Mật khẩu tạm',
        generatePassword: 'Tạo ngẫu nhiên',
        showPassword: 'Hiện',
        hidePassword: 'Ẩn',
        password: 'Mật khẩu',
        displayName: 'Tên hiển thị',
        email: 'Email (tùy chọn, nhập riêng)',
        allowedProjects: 'Dự án được phép (phân tách bằng dấu phẩy)',
        allowedProjectsHint: 'Phải là tập con của các dự án bạn quản lý.',
        rolePreset: 'Vai trò',
        advancedSectionSummary: 'Giới hạn Quota, Chống Spam & MCP nâng cao (tuỳ chọn)',
        advancedCustomMcpHint: 'Chỉ chỉnh khi thành viên này cần quyền MCP khác với mặc định của vai trò đã chọn.',
        quotaLimits: 'Hạn mức AI & Chống Spam (trong trần dự án)',
        issuePat: 'Tự động tạo Token kết nối CodeVista ngay',
        patTtl: 'Thời hạn Token (ngày, tùy chọn)',
        patTtlHint: 'Để trống để dùng thời hạn mặc định của dự án.',
        allowedModelsHint: 'Danh sách alias model tùy chọn, phân tách bằng dấu phẩy.',
        createSubmit: 'Tạo thành viên & Token',
        createHint: 'Chỉ cần 4 thông tin cơ bản để tạo tài khoản và nhận ngay Bộ cài đặt CodeVista gửi cho thành viên.',
        handoverTitle: 'Gửi cho thành viên mới — Cài đặt CodeVista trong 30 giây',
        handoverWarning: 'Chỉ hiển thị MỘT LẦN. Hãy sao chép và gửi ngay cho thành viên mới qua kênh nội bộ an toàn.',
        handoverCredsTitle: '1. Thông tin đăng nhập & Token',
        handoverCodevistaTitle: '2. Cấu hình codevista.json (dùng ngay)',
        handoverCliTitle: '3. Lệnh kiểm tra nhanh (CLI)',
        handoverCopyCreds: 'Sao chép tài khoản',
        handoverCopyJson: 'Sao chép JSON',
        handoverCopyCli: 'Sao chép lệnh CLI',
        handoverCopyAll: 'Sao chép tất cả',
        handoverTokenLabel: 'Token kết nối (pb_pat_*)',
        handoverSaveHint: 'Lưu nội dung JSON vào ~/.config/codevista/codevista.json (hoặc thư mục gốc dự án), sau đó chạy lệnh CLI bên dưới.',
        handoverTempPwNote: 'Nhắc thành viên đổi mật khẩu tạm ngay sau lần đăng nhập đầu tiên.',
        editTitle: 'Sửa người dùng / Hạn mức',
        editSubmit: 'Lưu thay đổi',
        resetTitle: 'Đặt lại mật khẩu',
        newPassword: 'Mật khẩu mới (tối thiểu 8 ký tự)',
        confirmPassword: 'Xác nhận mật khẩu mới',
        revokeSessions: 'Thu hồi phiên hoạt động và refresh token OAuth',
        resetSubmit: 'Đặt lại mật khẩu',
        offboardTitle: 'Cho nghỉ việc 1-Click (Kill Switch)',
        offboardWarning: 'Thao tác này vô hiệu hóa vĩnh viễn tài khoản và thu hồi ngay mọi phiên, API key, gateway key, refresh token, mã OAuth, mã thiết bị và luồng đang chạy.',
        offboardReason: 'Lý do (tùy chọn)',
        offboardConfirm: 'Xác nhận cho nghỉ việc 1-Click',
        offboardResultTitle: 'Đã hoàn tất cho nghỉ việc',
        offboardSuccess: 'Đã cho người dùng nghỉ việc và thu hồi toàn bộ thông tin xác thực.',
        revokeSessionsCount: 'Phiên bị thu hồi',
        apiKeysRevoked: 'API key bị thu hồi',
        refreshTokensRevoked: 'Refresh token bị thu hồi',
        gatewayKeysRevoked: 'Gateway key bị thu hồi',
        oauthCodesInvalidated: 'Mã OAuth bị vô hiệu hóa',
        deviceCodesDenied: 'Mã thiết bị bị từ chối',
        streamsCancelled: 'Luồng hoạt động bị hủy',
        keysTitle: 'Cấp khóa theo phạm vi',
        keyType: 'Loại khóa',
        keyTypePat: 'Personal Access Token (pb_pat_*)',
        keyTypeGw: 'Gateway Key (pb_gw_*)',
        projectId: 'Mã dự án',
        ttlDays: 'TTL (ngày)',
        keyName: 'Tên khóa',
        issueKey: 'Cấp khóa theo phạm vi',
        keysList: 'Khóa đã cấp',
        keyPrefix: 'Tiền tố',
        keyTypeCol: 'Loại',
        keyProject: 'Dự án / Phạm vi',
        keyCreated: 'Ngày tạo',
        keyExpires: 'Hết hạn',
        keyLastUsed: 'Dùng lần cuối',
        keyStatus: 'Trạng thái',
        keyActive: 'Đang hoạt động',
        keyRevoked: 'Đã thu hồi',
        keyExpired: 'Hết hạn',
        revokeKey: 'Thu hồi',
        noKeys: 'Chưa có khóa nào được cấp cho người dùng này.',
        prefixOnlyNote: 'Chỉ liệt kê tiền tố và siêu dữ liệu khóa. Khóa dạng plaintext không bao giờ được lưu hoặc hiển thị lại.',
        copyOnceWarning: 'Sao chép khóa này ngay. Nó chỉ hiển thị MỘT LẦN và không thể khôi phục sau đó.',
        createdUserSecretTitle: 'Đã tạo người dùng đội ngũ — PAT ban đầu',
        secretShownOnce: 'Thông tin xác thực plaintext chỉ hiển thị một lần. Hãy lưu trữ an toàn ngay.',
        copied: 'Đã sao chép vào clipboard.',
        copyFailed: 'Không thể sao chép tự động. Hãy chọn và sao chép khóa thủ công.',
        copyKey: 'Sao chép khóa',
        validationPasswordMin: 'Mật khẩu phải có ít nhất 8 ký tự.',
        validationPasswordMatch: 'Mật khẩu không khớp.',
        validationProjectsRequired: 'Nhập ít nhất một dự án được phép.',
        validationUsernameRequired: 'Tên đăng nhập là bắt buộc.',
        validationNumber: 'Các trường hạn mức và TTL phải là số nguyên không âm.',
        validationTtl: 'TTL ngày phải là số nguyên dương.',
        errorGeneric: 'Yêu cầu thất bại.',
        accessDenied: 'Truy cập bị từ chối cho tài nguyên được yêu cầu.',
        seedUnlockTitle: 'Mở khóa Quản trị ODC',
        seedUnlockBody: 'Tài khoản Admin hiện vẫn đang dùng token mặc định khởi tạo (Day-0). Chế độ bảo mật ODC đang tạm khóa Quản lý Đội ngũ, AI Gateway và 10 Vai trò & MCP cho đến khi bạn xoay sang token bảo mật mới.',
        seedUnlockDetailLabel: 'Chi tiết từ hệ thống:',
        seedUnlockCta: 'Xoay Token Admin & Mở khóa ngay',
        seedUnlockBusy: 'Đang xoay token...',
        defaultKeyName: 'pm-issued',
        keyAlias: 'Alias',
        keyNameLabel: 'Tên',
        never: 'Chưa bao giờ',
        keyDismiss: 'Bỏ qua',
        offboardResultClose: 'Xong',
        liveHeading: 'Cuộc gọi đồng thời trực tiếp',
        liveHint: 'Theo dõi các cuộc gọi gateway đang chạy và xếp hàng cho dự án đã chọn.',
        liveAutoRefresh: 'Tự động làm mới',
        liveOff: 'Tắt',
        liveUpdated: 'Cập nhật lúc',
        liveActiveCalls: 'Cuộc gọi đang chạy',
        liveQueuedCalls: 'Cuộc gọi đang xếp hàng',
        liveActiveUsers: 'Người dùng hoạt động',
        liveSpamBlocked: 'Spam bị chặn 429',
        livePerUserHeading: 'Số lượng đồng thời theo người dùng',
        liveCallsHeading: 'Cuộc gọi trực tiếp',
        liveRole: 'Vai trò',
        liveActiveLimit: 'Đang chạy / Giới hạn',
        liveQueuedLimit: 'Đang xếp hàng / Giới hạn',
        liveInFlight: 'Đang xử lý',
        liveMinInterval: 'Khoảng cách tối thiểu (ms)',
        liveClientTypes: 'Loại ứng dụng',
        liveSpam: 'Spam 429',
        liveNoUsers: 'Không có người dùng đang chạy hoặc xếp hàng cho dự án này.',
        liveNoCalls: 'Hiện không có cuộc gọi trực tiếp.',
        liveColRequestId: 'Mã yêu cầu',
        liveColModel: 'Mô hình',
        liveColClientDevice: 'Ứng dụng / Thiết bị',
        liveColState: 'Trạng thái',
        liveColElapsedWait: 'Thời gian / Chờ (ms)',
        liveColStream: 'Luồng',
        liveElapsed: 'Thời gian',
        liveWait: 'Chờ',
        liveCancelled: 'Đã hủy cuộc gọi trực tiếp.',
        globalAuthPolicyLink: 'Chính sách Auth toàn hệ thống →',
        customBadge: 'Tùy biến (+{added}/-{removed})',
        customBadgeTooltip: 'Quyền đã tùy biến — Thêm: {added} · Gỡ: {removed}',
        capsDiffBadge: '+{added} / -{removed} tùy biến',
        capsResetToDefault: 'Đặt lại theo Role mặc định',
        inlineCapsHeading: 'Ghi đè quyền năng tùy biến theo người dùng',
        inlineCapsHint: 'Các quyền mặc định của vai trò được tự động chọn. Bật/tắt từng quyền để tùy biến riêng cho người dùng này.',
        inlineCapsSummary: 'Quyền năng ({count} đã chọn)',
        inlineCapsPmLockNotice: 'Các quyền bạn không sở hữu (hoặc chỉ dành cho Admin) đã bị khóa để chống leo thang quyền.',
        capLockedAdminOnly: 'Quyền chỉ dành cho Admin — PM không thể cấp hoặc ghi đè.',
        capLockedNotHeld: 'Đã khóa: bạn không sở hữu quyền này nên không thể cấp cho người khác.',
        capAdminTag: 'Admin',
        legacyRolesHeading: 'Vai trò kế thừa (Legacy — Chỉ tham chiếu)',
        legacyRolesLabel: 'Vai trò kế thừa (Legacy)',
        legacyBadge: 'Kế thừa',
        legacyRolesHint: 'Giữ lại để tương thích ngược (ví dụ tài khoản Client Portal). Đã cô lập khỏi MCP & LLM.',
        rolePresetCreate: 'Tạo Vai trò',
        rolePresetResetDefaults: 'Đặt lại mặc định',
        rolePresetEdit: 'Sửa',
        rolePresetDelete: 'Xóa',
        roleModalCreateTitle: 'Tạo Vai trò tùy chỉnh',
        roleModalEditTitle: 'Sửa Vai trò',
        roleIdLabel: 'Mã vai trò (slug)',
        roleDisplayNameLabel: 'Tên hiển thị',
        roleDescLabel: 'Mô tả',
        roleBaseLabel: 'Vai trò gốc',
        roleDefaultRouteLabel: 'Trang mặc định',
        roleCreatableByPmLabel: 'Cho phép PM tạo / gán người dùng với vai trò này',
        roleLlmEnabledLabel: 'Bật truy cập LLM Gateway',
        roleSaved: 'Đã lưu cấu hình vai trò.',
        roleDeleted: 'Đã xóa vai trò tùy chỉnh.',
        roleDeleteConfirm: 'Xóa vai trò tùy chỉnh "{id}"? Thao tác này không thể hoàn tác.',
        roleResetConfirm: 'Đặt lại toàn bộ 10 vai trò hệ thống về mặc định ban đầu?',
        roleResetDone: 'Đã khôi phục vai trò mặc định.',
        roleIdRequired: 'Mã vai trò phải theo định dạng ^[a-z][a-z0-9_-]{1,31}$.',
        roleDisplayNameRequired: 'Tên hiển thị là bắt buộc.',
        rolePreviewCaps: 'Quyền mặc định',
        roleLegacyNote: 'Vai trò kế thừa bị cô lập: MCP và LLM luôn bị tắt.'
    }
};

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
    const loc = activeLocale();
    let text = (TR[loc] && TR[loc][key]) || TR.vi[key] || TR.en[key] || key;
    if (vars && typeof vars === 'object') {
        text = String(text).replace(/\{([a-zA-Z0-9_]+)\}/g, (match, token) => (
            Object.prototype.hasOwnProperty.call(vars, token) && vars[token] !== undefined && vars[token] !== null
                ? String(vars[token])
                : match
        ));
    }
    return text;
}

function isAdminAccount() {
    const acct = PBWorkbench && typeof PBWorkbench.getAccount === 'function'
        ? PBWorkbench.getAccount()
        : null;
    return String(acct?.role || '').trim().toLowerCase() === 'admin';
}

function getActiveMembershipRole(projectId = '') {
    const acct = PBWorkbench && typeof PBWorkbench.getAccount === 'function'
        ? PBWorkbench.getAccount()
        : null;
    if (!acct || typeof acct !== 'object') return '';
    if (String(acct.role || '').trim().toLowerCase() === 'admin') return 'admin';
    const rawPid = String(projectId || state.projectId || '').trim();
    const basePid = rawPid.split(':')[0].split('@')[0].trim();
    const map = acct.project_memberships;
    if (map && typeof map === 'object' && basePid) {
        if (Object.prototype.hasOwnProperty.call(map, basePid)) {
            return String(map[basePid] || '').trim().toLowerCase();
        }
        const lower = basePid.toLowerCase();
        for (const [k, v] of Object.entries(map)) {
            if (String(k || '').trim().toLowerCase() === lower) {
                return String(v || '').trim().toLowerCase();
            }
        }
    }
    const allowed = Array.isArray(acct.allowed_projects)
        ? acct.allowed_projects.map(p => String(p || '').trim())
        : parseList(acct.allowed_projects);
    if (allowed.includes('__none__')) return '';
    if (allowed.includes('*')) return 'member';
    if (basePid && allowed.includes(basePid)) return 'member';
    return '';
}

function isLeadOnlyActor(projectId = '') {
    if (isAdminAccount()) return false;
    const caps = getActorCapabilitySet();
    if (caps.has('iam:manage_team')) return false;
    return getActiveMembershipRole(projectId) === 'lead';
}

function membershipRoleLabel(role) {
    const key = String(role || 'member').trim().toLowerCase();
    if (key === 'lead') return tr('memRoleLead');
    if (key === 'kb_reader') return tr('memRoleKbReader');
    if (key === 'doc_reader') return tr('memRoleDocReader');
    return tr('memRoleMember');
}

function membershipRolePillClass(role) {
    const key = String(role || 'member').trim().toLowerCase();
    if (key === 'lead') return 'ges-pmt-pill-ok';
    if (key === 'kb_reader') return 'ges-pmt-pill-info';
    if (key === 'doc_reader') return 'ges-pmt-pill-warn';
    return '';
}

function renderMembershipRoleOptionsHtml(selectedRole = 'kb_reader', { allowLead = true } = {}) {
    const options = [
        { value: 'kb_reader', label: tr('memRoleKbReader') },
        { value: 'doc_reader', label: tr('memRoleDocReader') },
        { value: 'member', label: tr('memRoleMember') }
    ];
    if (allowLead) {
        options.unshift({ value: 'lead', label: tr('memRoleLead') });
    }
    return options.map(opt => (
        `<option value="${esc(opt.value)}" ${opt.value === selectedRole ? 'selected' : ''}>${esc(opt.label)}</option>`
    )).join('');
}

function getActorCapabilitySet() {
    const acct = PBWorkbench && typeof PBWorkbench.getAccount === 'function'
        ? PBWorkbench.getAccount()
        : null;
    const raw = Array.isArray(acct?.capabilities) ? acct.capabilities : [];
    return new Set(raw.map(c => String(c || '').trim()).filter(Boolean));
}

function isCapLockedForActor(item) {
    if (isAdminAccount()) return { locked: false, reason: '' };
    const id = typeof item === 'string' ? item : String(item?.id || '').trim();
    const adminOnly = typeof item === 'object' && item !== null
        ? Boolean(item.admin_only || PM_ADMIN_ONLY_CAPS.has(id))
        : PM_ADMIN_ONLY_CAPS.has(id);
    if (adminOnly) return { locked: true, reason: tr('capLockedAdminOnly') };
    const actorCaps = getActorCapabilitySet();
    if (!actorCaps.has(id)) return { locked: true, reason: tr('capLockedNotHeld') };
    return { locked: false, reason: '' };
}

function findRoleSpec(name) {
    const key = String(name || '').trim().toLowerCase();
    if (!key) return null;
    const fromPresets = (state.presets || []).find(p => (
        String(p?.role_preset || p?.role_id || '').trim().toLowerCase() === key
    ));
    if (fromPresets) return fromPresets;
    const fromLegacy = (state.legacyRoles || []).find(p => (
        String(p?.role_preset || p?.role_id || '').trim().toLowerCase() === key
    ));
    return fromLegacy || null;
}

function presetDisplay(name) {
    const key = String(name || '').trim().toLowerCase();
    const match = findRoleSpec(key);
    const dynamicLabel = String(match?.display_name || '').trim();
    if (dynamicLabel) return dynamicLabel;
    const meta = PRESET_META[key];
    if (!meta) return key || tr('notSet');
    return activeLocale() === 'vi' ? meta.vi : meta.en;
}

function presetDescription(preset) {
    const key = String(preset?.role_preset || '').trim().toLowerCase();
    const meta = PRESET_META[key];
    if (activeLocale() === 'vi' && meta?.descVi) return meta.descVi;
    if (activeLocale() === 'en' && meta?.descEn) return meta.descEn;
    return String(preset?.description || meta?.descVi || meta?.descEn || '').trim();
}

function presetCardLabel(preset) {
    const dynamicLabel = String(preset?.display_name || '').trim();
    if (dynamicLabel) return dynamicLabel;
    return presetDisplay(preset?.role_preset);
}

function presetIcon(name) {
    const key = String(name || '').trim().toLowerCase();
    return PRESET_META[key]?.icon || 'fa-id-badge';
}

function pmPermFlag(value, fallback = false) {
    if (value === true || value === 1 || value === '1' || value === 'true') return true;
    if (value === false || value === 0 || value === '0' || value === 'false') return false;
    return fallback;
}

function pmStringList(value) {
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

function pmUniqueStrings(list) {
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

function pmPermGroupFallback(capId) {
    const prefix = String(capId || '').split(':')[0].trim().toLowerCase();
    return PM_PERM_GROUP_FALLBACK[prefix] || 'other';
}

function pmNormalizePermGroups(raw) {
    if (!Array.isArray(raw)) return [];
    const seen = new Set();
    const out = [];
    raw.forEach((item) => {
        if (!item || typeof item !== 'object') return;
        const id = String(item.id || '').trim().toLowerCase();
        if (!id || seen.has(id)) return;
        seen.add(id);
        out.push({
            id,
            label: String(item.label || PM_PERM_GROUP_DEFAULT_LABELS[id] || id).trim(),
            description: String(item.description || '').trim()
        });
    });
    return out;
}

function pmNormalizePermGroup(rawGroup, capId) {
    const raw = String(rawGroup || '').trim();
    if (raw) {
        const lower = raw.toLowerCase();
        if (PM_PERM_GROUP_ORDER.includes(lower)) return lower;
        if (lower.includes('workflow')) return 'workflow_automation';
        if (lower.includes('knowledge') || lower.includes('doc')) return 'knowledge_docs';
        if (lower.includes('download') || lower.includes('export')) return 'download_export';
        if (lower.includes('pm') || lower.includes('ba') || lower.includes('qc')) return 'pm_ba_qc';
        if (lower.includes('code') || lower.includes('mcp') || lower.includes('graph')) return 'code_mcp';
        if (lower.includes('llm') || lower.includes('gateway')) return 'llm_gateway';
        if (lower.includes('team') || lower.includes('iam')) return 'team_iam';
        if (lower.includes('audit') || lower.includes('security')) return 'audit_security';
        return lower;
    }
    return pmPermGroupFallback(capId);
}

function pmGetPermGroupLabel(groupId) {
    const key = String(groupId || 'other').trim().toLowerCase();
    const match = (state.permissionGroups || []).find(g => g.id === key);
    if (match && match.label) return localizeBilingualLabel(match.label);
    const fallback = PM_PERM_GROUP_DEFAULT_LABELS[key] || groupId || 'Other';
    return localizeBilingualLabel(fallback);
}

function pmNormalizeCatalogItem(item) {
    if (typeof item === 'string') {
        const id = item.trim();
        if (!id) return null;
        return {
            id,
            group: pmNormalizePermGroup('', id),
            label: id,
            description: '',
            admin_only: PM_ADMIN_ONLY_CAPS.has(id)
        };
    }
    if (!item || typeof item !== 'object') return null;
    const rawId = item.id ?? item.capability ?? item.key ?? item.name ?? item.value;
    const id = rawId === null || rawId === undefined ? '' : String(rawId).trim();
    if (!id) return null;
    const labelRaw = item.label ?? item.title ?? item.name ?? id;
    return {
        id,
        group: pmNormalizePermGroup(
            item.group ?? item.category ?? item.section ?? item.group_label ?? '',
            id
        ),
        label: String(labelRaw || id),
        description: String(item.description ?? item.help ?? item.hint ?? ''),
        admin_only: pmPermFlag(item.admin_only ?? item.adminOnly, PM_ADMIN_ONLY_CAPS.has(id))
    };
}

function pmNormalizeCatalog(raw) {
    let list = [];
    if (Array.isArray(raw)) {
        list = raw;
    } else if (raw && typeof raw === 'object') {
        list = Object.entries(raw).map(([key, value]) => (
            value && typeof value === 'object' && !Array.isArray(value)
                ? { id: key, ...value }
                : { id: key }
        ));
    }
    const seen = new Set();
    const out = [];
    list.forEach((item) => {
        const normalized = pmNormalizeCatalogItem(item);
        if (!normalized || seen.has(normalized.id)) return;
        seen.add(normalized.id);
        out.push(normalized);
    });
    return out;
}

function pmBuildCatalogWithExtras(catalogRaw, extraIds) {
    let catalog = pmNormalizeCatalog(catalogRaw);
    if (!catalog.length) catalog = pmNormalizeCatalog(state.permissionCatalog);
    if (!catalog.length) catalog = pmNormalizeCatalog(PM_FALLBACK_PERMISSION_CATALOG);
    const seen = new Set(catalog.map(item => item.id));
    (Array.isArray(extraIds) ? extraIds : []).forEach((rawId) => {
        const id = String(rawId || '').trim();
        if (!id || seen.has(id)) return;
        seen.add(id);
        const fallbackMeta = PM_FALLBACK_PERMISSION_CATALOG.find(item => item.id === id);
        catalog.push(fallbackMeta || {
            id,
            group: pmNormalizePermGroup('', id),
            label: id,
            description: '',
            admin_only: PM_ADMIN_ONLY_CAPS.has(id)
        });
    });
    return catalog;
}

function pmGroupPermissions(catalog, { includeAdminOnly = false } = {}) {
    const map = new Map();
    (Array.isArray(catalog) ? catalog : [])
        .filter(item => includeAdminOnly || !item.admin_only)
        .forEach((item) => {
            const group = item.group || 'other';
            if (!map.has(group)) map.set(group, []);
            map.get(group).push(item);
        });
    const order = (state.permissionGroups && state.permissionGroups.length)
        ? state.permissionGroups.map(g => g.id)
        : PM_PERM_GROUP_ORDER;
    const rank = (group) => {
        const idx = order.findIndex(g => g.toLowerCase() === String(group).toLowerCase());
        if (idx !== -1) return idx;
        const fbIdx = PM_PERM_GROUP_ORDER.findIndex(g => g.toLowerCase() === String(group).toLowerCase());
        return fbIdx === -1 ? PM_PERM_GROUP_ORDER.length + 10 : fbIdx;
    };
    return Array.from(map.entries())
        .sort((a, b) => rank(a[0]) - rank(b[0]) || a[0].localeCompare(b[0]))
        .map(([group, items]) => ({ group, label: pmGetPermGroupLabel(group), items }));
}

function pmComputeCapsDiff(defaultCaps, selectedSet) {
    const defaults = pmUniqueStrings(defaultCaps || []);
    const defaultSet = new Set(defaults);
    const sel = selectedSet instanceof Set ? selectedSet : new Set(selectedSet || []);
    const added = Array.from(sel).filter(id => id && !defaultSet.has(id));
    const removed = defaults.filter(id => !sel.has(id));
    return { added, removed, customized: added.length > 0 || removed.length > 0 };
}

function pmParseMcpList(value) {
    if (Array.isArray(value)) return pmUniqueStrings(value);
    if (typeof value === 'string' && value.trim()) {
        const raw = value.trim();
        if (raw.startsWith('[')) {
            try {
                const parsed = JSON.parse(raw);
                if (Array.isArray(parsed)) return pmUniqueStrings(parsed);
            } catch (_) {
                // Fall through to CSV parsing.
            }
        }
        return pmUniqueStrings(raw.split(/[,\n]/));
    }
    return [];
}

function pmNormalizeMcpAccess(value) {
    const s = String(value || '').trim().toLowerCase();
    if (s === 'write' || s === 'admin' || s === 'read') return s;
    return 'read';
}

function pmMcpAccessBadgeHtml(access) {
    const kind = pmNormalizeMcpAccess(access);
    const key = kind === 'write'
        ? 'mcpAccessWrite'
        : (kind === 'admin' ? 'mcpAccessAdmin' : 'mcpAccessRead');
    return `<span class="ges-mcp-badge-${kind}">${esc(tr(key))}</span>`;
}

function pmNormalizeMcpCatalog(raw) {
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
        const id = String(item.id ?? item.tool ?? item.name ?? item.value ?? '').trim();
        if (!id || seen.has(id)) return;
        const adminOnly = item.admin_only ?? item.adminOnly;
        const isAdminOnly = adminOnly === true || adminOnly === 1 || adminOnly === '1'
            || adminOnly === 'true' || adminOnly === 'True';
        seen.add(id);
        out.push({
            id,
            group: String(item.group ?? item.category ?? 'MCP Tools').trim() || 'MCP Tools',
            label: String(item.label ?? item.title ?? item.name ?? id).trim() || id,
            description: String(item.description ?? item.help ?? item.hint ?? ''),
            access: pmNormalizeMcpAccess(item.access ?? item.permission ?? item.mode ?? item.kind),
            admin_only: isAdminOnly
        });
    });
    return out;
}

function pmNormalizeMcpGroups(raw) {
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
        const id = String(item.id ?? item.group ?? item.key ?? item.value ?? '').trim();
        if (!id || seen.has(id)) return;
        seen.add(id);
        out.push({ id, label: String(item.label ?? item.title ?? item.name ?? id).trim() || id });
    });
    return out;
}

function pmMcpGroupsWithItems(catalog, groups) {
    const groupDefs = pmNormalizeMcpGroups(groups);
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

function pmMcpScopeFromTools(rawList) {
    const items = pmUniqueStrings(pmParseMcpList(rawList));
    if (items.includes('*')) return { mode: 'all', selected: [] };
    const filtered = items.filter(id => id !== '__none__' && id !== '*');
    return { mode: filtered.length ? 'custom' : 'none', selected: filtered };
}

function pmRoleMcpScopeFromRaw(mcpToolsRaw, allowedToolsRaw) {
    const rawList = pmParseMcpList(mcpToolsRaw);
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
        ? pmParseMcpList(allowedStr)
        : [];
    const explicit = pmUniqueStrings([
        ...rawList.filter(id => id !== '*' && id !== '__none__'),
        ...allowedList
    ]);
    if (explicit.length) return { mode: 'custom', selected: explicit };
    return { mode: 'none', selected: [] };
}

function pmVisibleMcpCatalog() {
    return (Array.isArray(state.mcpToolCatalog) ? state.mcpToolCatalog : [])
        .filter(item => !item.admin_only);
}

function pmMcpAllIds(extraLists = []) {
    const ids = pmUniqueStrings(pmVisibleMcpCatalog().map(item => item.id));
    (extraLists || []).forEach(list => {
        pmParseMcpList(list).forEach((id) => {
            if (id && id !== '*' && id !== '__none__' && !ids.includes(id)) ids.push(id);
        });
    });
    return ids;
}

function pmMcpResolvedSet(mode, selected, allIds) {
    if (mode === 'all') return new Set(allIds || []);
    if (mode === 'none') return new Set();
    return new Set(pmUniqueStrings(selected).filter(id => id !== '*' && id !== '__none__'));
}

function pmComputeMcpDiff(defaultMode, defaultSelected, effectiveMode, effectiveSelected, catalogIds) {
    const allIds = pmUniqueStrings([
        ...(Array.isArray(catalogIds) ? catalogIds : []),
        ...(defaultMode === 'custom' ? pmUniqueStrings(defaultSelected) : []),
        ...(effectiveMode === 'custom' ? pmUniqueStrings(effectiveSelected) : [])
    ]);
    const defaults = pmMcpResolvedSet(defaultMode, defaultSelected, allIds);
    const effective = pmMcpResolvedSet(effectiveMode, effectiveSelected, allIds);
    return {
        added: Array.from(effective).filter(id => !defaults.has(id)),
        removed: Array.from(defaults).filter(id => !effective.has(id))
    };
}

function pmMcpPayloadList(mode, selected) {
    if (mode === 'all') return ['*'];
    if (mode === 'none') return [];
    return pmUniqueStrings(selected).filter(id => id !== '*' && id !== '__none__');
}

function pmBuildMcpCatalogWithExtras(extraLists = []) {
    const catalog = pmVisibleMcpCatalog().slice();
    const seen = new Set(catalog.map(item => item.id));
    const hiddenAdminIds = new Set(
        (Array.isArray(state.mcpToolCatalog) ? state.mcpToolCatalog : [])
            .filter(item => item.admin_only)
            .map(item => item.id)
    );
    (extraLists || []).forEach(list => {
        pmParseMcpList(list).forEach((id) => {
            if (!id || id === '*' || id === '__none__' || seen.has(id) || hiddenAdminIds.has(id)) return;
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
    });
    return catalog;
}

function pmPresetMcpBadgeHtml(preset) {
    const scope = pmRoleMcpScopeFromRaw(preset?.mcp_tools, preset?.allowed_tools ?? preset?.allowed_mcp_tools);
    const count = scope.mode === 'custom'
        ? scope.selected.length
        : (scope.mode === 'all' ? pmVisibleMcpCatalog().length : 0);
    const text = scope.mode === 'all'
        ? tr('mcpBadgeAll')
        : (scope.mode === 'none' ? tr('mcpBadgeNone') : tr('mcpBadgeCount', { count }));
    const cls = scope.mode === 'all'
        ? 'ges-pmt-pill-ok'
        : (scope.mode === 'none' ? 'ges-pmt-pill-danger' : 'ges-pmt-pill-info');
    return `<span class="ges-pmt-pill ${cls}">${esc(text)}</span>`;
}

let hostContainer = null;
let initialized = false;
let contextDirty = false;
let liveRefreshTimer = null;

const state = {
    projectId: 'default',
    sourceId: '',
    branch: 'main',
    activeTab: 'presets', // presets | directory | memberships | usage-audit | live
    membershipRestrictedRole: '',
    forbidden: false,
    forbiddenDetail: '',
    unlocking: false,
    presets: [],
    legacyRoles: [],
    permissionCatalog: [],
    permissionGroups: [],
    mcpToolCatalog: [],
    mcpToolGroups: [],
    projectPolicy: null,
    selectedPreset: 'developer',
    presetsProjectId: '',
    users: [],
    filters: {
        projectId: '',
        status: '',
        preset: ''
    },
    loading: {
        presets: false,
        users: false,
        usage: false,
        audit: false
    },
    errors: {
        presets: '',
        users: '',
        usage: '',
        audit: ''
    },
    usageProjectId: '',
    usageDays: 7,
    auditLimit: 100,
    usage: null,
    audit: null,
    live: {
        data: null,
        loading: false,
        error: '',
        projectId: '',
        refreshMs: 0,
        loadedAt: '',
        cancellingId: ''
    },
    memberships: {
        projectId: '',
        items: [],
        loading: false,
        error: '',
        savingUser: '',
        form: {
            username: '',
            membership_role: 'kb_reader'
        }
    },
    modal: null,
    keys: {
        open: false,
        username: '',
        gateway_keys: [],
        api_keys: [],
        loading: false,
        error: '',
        issuing: false,
        revokingKeyId: '',
        issued: null,
        form: {
            key_type: 'pat',
            project_id: '',
            ttl_days: '',
            name: 'pm-issued'
        }
    }
};

// =========================================================================
// Styles
// =========================================================================

function injectStyles() {
    if (typeof document === 'undefined' || document.getElementById(STYLE_ID)) return;
    const style = document.createElement('style');
    style.id = STYLE_ID;
    style.textContent = `
        .ges-pmt-shell { display: flex; flex-direction: column; gap: 1rem; }
        .ges-pmt-header-bar { display: flex; align-items: flex-start; justify-content: space-between; gap: 1rem; flex-wrap: wrap; }
        .ges-pmt-header-actions { display: flex; align-items: center; gap: 0.5rem; flex-wrap: wrap; }
        .ges-pmt-subtabs { display: flex; align-items: center; gap: 0.4rem; flex-wrap: wrap; border-bottom: 1px solid var(--border-subtle); padding-bottom: 0.5rem; }
        .ges-pmt-subtab-btn {
            display: inline-flex; align-items: center; gap: 0.45rem;
            padding: 0.48rem 0.85rem; border-radius: var(--radius-sm);
            border: 1px solid var(--border-subtle); background: var(--bg-surface);
            color: var(--text-muted); font-size: 0.83rem; font-weight: 600; cursor: pointer;
            transition: all var(--transition);
        }
        .ges-pmt-subtab-btn:hover { color: var(--text-primary); border-color: var(--border-strong); background: var(--bg-elevated); }
        .ges-pmt-subtab-btn.is-active { background: var(--brand-tint); color: var(--brand); border-color: color-mix(in oklab, var(--brand) 45%, transparent); }
        .ges-pmt-count-badge {
            display: inline-flex; align-items: center; justify-content: center;
            min-width: 1.25rem; height: 1.25rem; padding: 0 0.35rem; border-radius: 999px;
            font-size: 0.7rem; font-weight: 700; font-family: var(--font-mono);
            background: var(--bg-elevated); color: var(--text-primary);
        }
        .ges-pmt-panel { display: flex; flex-direction: column; gap: 0.85rem; }
        .ges-pmt-toolbar { display: flex; align-items: flex-end; gap: 0.6rem; flex-wrap: wrap; padding: 0.8rem; border-radius: var(--radius-md); background: var(--bg-surface); border: 1px solid var(--border-subtle); }
        .ges-pmt-field { display: flex; flex-direction: column; gap: 0.25rem; min-width: 160px; }
        .ges-pmt-field label { font-size: 0.74rem; font-weight: 600; color: var(--text-muted); }
        .ges-pmt-input, .ges-pmt-select, .ges-pmt-textarea {
            padding: 0.45rem 0.65rem; border-radius: var(--radius-sm);
            border: 1px solid var(--border-subtle); background: var(--bg-canvas);
            color: var(--text-primary); font-size: 0.84rem; font-family: var(--font-sans);
        }
        .ges-pmt-textarea { resize: vertical; min-height: 72px; }
        .ges-pmt-input:focus, .ges-pmt-select:focus, .ges-pmt-textarea:focus { outline: 2px solid color-mix(in oklab, var(--brand) 35%, transparent); border-color: var(--brand); }
        .ges-pmt-btn {
            display: inline-flex; align-items: center; justify-content: center; gap: 0.4rem;
            padding: 0.45rem 0.75rem; border-radius: var(--radius-sm); border: 1px solid var(--border-subtle);
            background: var(--bg-elevated); color: var(--text-primary); font-size: 0.8rem; font-weight: 600; cursor: pointer;
            transition: all var(--transition);
        }
        .ges-pmt-btn:hover:not(:disabled) { border-color: var(--border-strong); background: var(--bg-surface); }
        .ges-pmt-btn:disabled { opacity: 0.55; cursor: not-allowed; }
        .ges-pmt-btn-primary { background: var(--brand); border-color: var(--brand); color: #fff; }
        .ges-pmt-btn-primary:hover:not(:disabled) { filter: brightness(1.05); background: var(--brand); }
        .ges-pmt-btn-danger { background: var(--danger); border-color: var(--danger); color: #fff; }
        .ges-pmt-btn-danger:hover:not(:disabled) { filter: brightness(1.05); background: var(--danger); }
        .ges-pmt-btn-sm { padding: 0.3rem 0.55rem; font-size: 0.74rem; }
        .ges-pmt-pill {
            display: inline-flex; align-items: center; gap: 0.3rem;
            padding: 0.16rem 0.55rem; border-radius: 999px; font-size: 0.72rem; font-weight: 700;
            border: 1px solid var(--border-subtle); background: var(--bg-elevated); color: var(--text-primary);
        }
        .ges-pmt-pill-ok { background: var(--success-tint); color: var(--success); border-color: color-mix(in oklab, var(--success) 40%, transparent); }
        .ges-pmt-pill-warn { background: var(--amber-tint); color: var(--amber); border-color: color-mix(in oklab, var(--amber) 40%, transparent); }
        .ges-pmt-pill-danger { background: var(--danger-tint); color: var(--danger); border-color: color-mix(in oklab, var(--danger) 40%, transparent); }
        .ges-pmt-pill-info { background: var(--info-tint); color: var(--info); border-color: color-mix(in oklab, var(--info) 40%, transparent); }
        .ges-pmt-policy-card { padding: 0.75rem 0.9rem; border-radius: var(--radius-md); border: 1px solid var(--border-subtle); background: var(--bg-surface); display: flex; flex-direction: column; gap: 0.45rem; }
        .ges-pmt-policy-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 0.5rem; }
        .ges-pmt-policy-item { padding: 0.45rem 0.6rem; border-radius: var(--radius-sm); background: var(--bg-canvas); border: 1px solid var(--border-subtle); display: flex; flex-direction: column; gap: 0.1rem; font-size: 0.78rem; }
        .ges-pmt-policy-label { font-size: 0.68rem; text-transform: uppercase; letter-spacing: 0.04em; color: var(--text-muted); font-weight: 700; }
        .ges-pmt-policy-value { font-weight: 700; font-family: var(--font-mono); color: var(--text-primary); word-break: break-word; }
        .ges-pmt-preset-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(230px, 1fr)); gap: 0.75rem; }
        .ges-pmt-preset-card {
            text-align: left; display: flex; flex-direction: column; gap: 0.55rem;
            padding: 0.9rem; border-radius: var(--radius-md); border: 1px solid var(--border-subtle);
            background: var(--bg-surface); color: var(--text-primary); cursor: pointer;
            transition: all var(--transition); font-family: var(--font-sans);
        }
        .ges-pmt-preset-card:hover { border-color: var(--brand); box-shadow: var(--shadow-card); transform: translateY(-1px); }
        .ges-pmt-preset-card.is-selected { border-color: var(--brand); background: var(--brand-tint); }
        .ges-pmt-preset-head { display: flex; align-items: center; justify-content: space-between; gap: 0.5rem; }
        .ges-pmt-preset-title { font-size: 0.95rem; font-weight: 700; display: flex; align-items: center; gap: 0.45rem; }
        .ges-pmt-chip-row { display: flex; flex-wrap: wrap; gap: 0.3rem; }
        .ges-pmt-chip {
            display: inline-flex; align-items: center; padding: 0.1rem 0.45rem; border-radius: 999px;
            font-size: 0.68rem; font-family: var(--font-mono); border: 1px solid var(--border-subtle);
            background: var(--bg-canvas); color: var(--text-muted);
        }
        .ges-pmt-table-wrap { overflow-x: auto; border: 1px solid var(--border-subtle); border-radius: var(--radius-sm); background: var(--bg-surface); }
        .ges-pmt-table { width: 100%; border-collapse: collapse; font-size: 0.81rem; }
        .ges-pmt-table th, .ges-pmt-table td { padding: 0.5rem 0.6rem; text-align: left; border-bottom: 1px solid var(--border-subtle); vertical-align: top; }
        .ges-pmt-table th { font-size: 0.7rem; text-transform: uppercase; letter-spacing: 0.04em; color: var(--text-muted); background: var(--bg-elevated); white-space: nowrap; }
        .ges-pmt-table tr.is-muted td { opacity: 0.68; }
        .ges-pmt-mono { font-family: var(--font-mono); font-size: 0.76rem; word-break: break-word; }
        .ges-pmt-actions-cell { display: flex; flex-wrap: wrap; gap: 0.3rem; }
        .ges-pmt-kpi-strip { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 0.6rem; }
        .ges-pmt-kpi { padding: 0.65rem 0.75rem; border-radius: var(--radius-sm); border: 1px solid var(--border-subtle); background: var(--bg-surface); display: flex; flex-direction: column; gap: 0.15rem; }
        .ges-pmt-kpi-label { font-size: 0.7rem; color: var(--text-muted); font-weight: 600; text-transform: uppercase; letter-spacing: 0.03em; }
        .ges-pmt-kpi-value { font-size: 1.25rem; font-weight: 800; font-family: var(--font-mono); color: var(--text-primary); }
        .ges-pmt-section-title { margin: 0; font-size: 0.92rem; font-weight: 700; }
        .ges-pmt-card { padding: 0.85rem; border-radius: var(--radius-md); border: 1px solid var(--border-subtle); background: var(--bg-surface); display: flex; flex-direction: column; gap: 0.55rem; }
        .ges-pmt-alert-err { padding: 0.6rem 0.75rem; border-radius: var(--radius-sm); background: var(--danger-tint); border: 1px solid color-mix(in oklab, var(--danger) 35%, transparent); color: var(--danger); font-size: 0.81rem; }
        .ges-pmt-alert-warn { padding: 0.65rem 0.8rem; border-radius: var(--radius-sm); background: var(--amber-tint); border: 1px solid color-mix(in oklab, var(--amber) 35%, transparent); color: var(--text-primary); font-size: 0.82rem; }
        .ges-pmt-alert-info { padding: 0.6rem 0.75rem; border-radius: var(--radius-sm); background: var(--info-tint); border: 1px solid color-mix(in oklab, var(--info) 35%, transparent); color: var(--text-primary); font-size: 0.81rem; }
        .ges-pmt-placeholder { padding: 0.85rem; border-radius: var(--radius-sm); border: 1px dashed var(--border-subtle); background: var(--bg-canvas); color: var(--text-muted); font-size: 0.82rem; text-align: center; }
        .ges-pmt-dialog {
            position: fixed; inset: 0; margin: auto;
            width: min(640px, calc(100vw - 32px)); max-height: calc(100dvh - 32px); overflow-y: auto;
            border: 1px solid var(--ges-border-strong, var(--border-strong)); border-radius: 12px;
            background: var(--ges-surface, var(--bg-surface)); color: var(--ges-text, var(--text-primary));
            box-shadow: var(--ges-shadow-popover, var(--shadow-overlay)); padding: 0;
            overscroll-behavior: contain;
        }
        .ges-pmt-dialog::backdrop { background: rgba(15, 23, 42, 0.58); backdrop-filter: blur(2px); }
        .ges-pmt-modal-inner { display: flex; flex-direction: column; gap: 0.85rem; padding: 1rem 1.1rem; }
        .ges-pmt-modal-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 0.75rem; }
        .ges-pmt-modal-title { margin: 0; font-size: 1rem; font-weight: 700; }
        .ges-pmt-modal-form { display: flex; flex-direction: column; gap: 0.7rem; }
        .ges-pmt-form-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 0.65rem; }
        .ges-pmt-form-actions { display: flex; justify-content: flex-end; gap: 0.5rem; flex-wrap: wrap; padding-top: 0.35rem; }
        .ges-pmt-check-row { display: flex; align-items: center; gap: 0.45rem; font-size: 0.82rem; }
        .ges-pmt-perm-text { display: flex; flex-direction: column; gap: 0.1rem; min-width: 0; }
        .ges-pmt-hint { font-size: 0.74rem; color: var(--text-muted); }
        .ges-pmt-secret-box {
            padding: 0.75rem 0.85rem; border-radius: var(--radius-sm);
            border: 1px solid color-mix(in oklab, var(--amber) 50%, transparent);
            background: var(--amber-tint); display: flex; flex-direction: column; gap: 0.5rem;
        }
        .ges-pmt-secret-code {
            display: block; padding: 0.55rem 0.65rem; border-radius: var(--radius-sm);
            background: var(--bg-canvas); border: 1px solid var(--border-subtle);
            font-family: var(--font-mono); font-size: 0.82rem; word-break: break-all; user-select: all;
        }
        .ges-pmt-drawer-dialog {
            position: fixed; inset: 0 0 0 auto; margin: 0; height: 100dvh; max-height: 100dvh;
            width: min(600px, 100vw); max-width: 100vw; overflow-y: auto;
            border: 0; border-left: 1px solid var(--ges-border-strong, var(--border-strong));
            background: var(--ges-surface, var(--bg-surface)); color: var(--ges-text, var(--text-primary));
            box-shadow: var(--ges-shadow-popover, var(--shadow-overlay)); padding: 0;
            overscroll-behavior: contain;
        }
        .ges-pmt-drawer-dialog::backdrop { background: rgba(15, 23, 42, 0.58); backdrop-filter: blur(2px); }
        .ges-pmt-drawer-inner { display: flex; flex-direction: column; gap: 0.85rem; padding: 1rem 1.1rem; }
        .ges-pmt-count-table { width: 100%; border-collapse: collapse; font-size: 0.82rem; }
        .ges-pmt-count-table td { padding: 0.4rem 0.5rem; border-bottom: 1px solid var(--border-subtle); }
        .ges-pmt-count-table td:last-child { text-align: right; font-family: var(--font-mono); font-weight: 700; }
        .ges-pmt-warning-list { margin: 0; padding-left: 1.15rem; display: flex; flex-direction: column; gap: 0.25rem; font-size: 0.82rem; }
        .ges-advanced-fieldset {
            border: 1px solid var(--border-subtle); border-radius: var(--radius-sm);
            background: var(--bg-canvas); padding: 0.65rem 0.8rem;
        }
        .ges-advanced-fieldset > summary {
            cursor: pointer; font-size: 0.82rem; font-weight: 700; color: var(--text-muted);
            list-style: none; display: flex; align-items: center; gap: 0.45rem;
        }
        .ges-advanced-fieldset > summary::-webkit-details-marker { display: none; }
        .ges-advanced-fieldset > summary::before {
            content: '▸'; font-size: 0.78rem; color: var(--brand); transition: transform 0.15s ease;
        }
        .ges-advanced-fieldset[open] > summary::before { transform: rotate(90deg); }
        .ges-advanced-body { display: flex; flex-direction: column; gap: 0.7rem; margin-top: 0.7rem; padding-top: 0.65rem; border-top: 1px solid var(--border-subtle); }
        .ges-pmt-pw-row { display: flex; align-items: center; gap: 0.4rem; }
        .ges-pmt-pw-row .ges-pmt-input { flex: 1 1 auto; min-width: 0; font-family: var(--font-mono); }
        .ges-pmt-preset-preview {
            display: flex; align-items: center; gap: 0.45rem; flex-wrap: wrap;
            padding: 0.4rem 0.6rem; border-radius: var(--radius-sm);
            border: 1px solid var(--border-subtle); background: var(--bg-canvas); font-size: 0.76rem; color: var(--text-muted);
        }
        .ges-pmt-auto-pat-box {
            padding: 0.55rem 0.7rem; border-radius: var(--radius-sm);
            border: 1px solid color-mix(in oklab, var(--brand) 38%, transparent);
            background: var(--brand-tint);
        }
        .ges-pmt-handover-section {
            display: flex; flex-direction: column; gap: 0.4rem; padding: 0.75rem 0.85rem;
            border-radius: var(--radius-sm); border: 1px solid var(--border-subtle); background: var(--bg-canvas);
        }
        .ges-pmt-handover-head { display: flex; align-items: center; justify-content: space-between; gap: 0.5rem; flex-wrap: wrap; }
        .ges-pmt-handover-kv { display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 0.4rem 0.75rem; font-size: 0.8rem; }
        .ges-pmt-handover-kv div { display: flex; flex-direction: column; gap: 0.1rem; min-width: 0; }
        .ges-pmt-handover-kv span { font-size: 0.69rem; font-weight: 700; color: var(--text-muted); text-transform: uppercase; letter-spacing: 0.03em; }
        .ges-pmt-handover-kv code { font-family: var(--font-mono); font-size: 0.8rem; word-break: break-all; }
        .ges-pmt-code-block {
            margin: 0; padding: 0.6rem 0.7rem; border-radius: var(--radius-sm);
            border: 1px solid var(--border-subtle); background: var(--bg-surface);
            font-family: var(--font-mono); font-size: 0.75rem; line-height: 1.45;
            overflow-x: auto; max-height: 220px; white-space: pre; user-select: all;
        }
        .ges-pmt-dialog-wide { width: min(760px, 95vw); }
        .ges-pmt-preset-card-wrap { display: flex; flex-direction: column; gap: 0.35rem; }
        .ges-pmt-preset-card-wrap .ges-pmt-preset-card { flex: 1 1 auto; }
        .ges-pmt-preset-actions { display: flex; align-items: center; gap: 0.35rem; flex-wrap: wrap; justify-content: flex-end; }
        .ges-pmt-legacy-section { display: flex; flex-direction: column; gap: 0.55rem; margin-top: 0.35rem; padding-top: 0.75rem; border-top: 1px dashed var(--border-subtle); }
        .ges-badge-custom { display: inline-flex; align-items: center; gap: 0.25rem; padding: 0.14rem 0.5rem; border-radius: 999px; font-size: 0.7rem; font-weight: 700; background: var(--amber-tint); color: var(--amber); border: 1px solid color-mix(in oklab, var(--amber) 45%, transparent); }
        .ges-badge-system { display: inline-flex; align-items: center; gap: 0.25rem; padding: 0.14rem 0.5rem; border-radius: 999px; font-size: 0.7rem; font-weight: 700; background: var(--bg-elevated); color: var(--text-muted); border: 1px solid var(--border-subtle); }
        .ges-perm-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 0.65rem; }
        .ges-perm-group { margin: 0; padding: 0.6rem 0.7rem; border: 1px solid var(--border-subtle); border-radius: var(--radius-sm); background: var(--bg-canvas); display: flex; flex-direction: column; gap: 0.35rem; min-width: 0; }
        .ges-perm-group > legend.ges-perm-group-title { font-size: 0.75rem; font-weight: 700; color: var(--text-primary); padding: 0 0.25rem; }
        .ges-perm-item { display: flex; align-items: flex-start; gap: 0.45rem; padding: 0.32rem 0.45rem; border-radius: var(--radius-sm); border: 1px solid transparent; font-size: 0.78rem; line-height: 1.35; cursor: pointer; }
        .ges-perm-item:hover:not(.is-locked) { background: var(--bg-elevated); }
        .ges-perm-item input[type="checkbox"] { margin: 0.15rem 0 0; width: 15px; height: 15px; flex: 0 0 15px; accent-color: var(--brand); }
        .ges-perm-item.is-added { border-color: color-mix(in oklab, var(--success) 45%, transparent); background: var(--success-tint); }
        .ges-perm-item.is-removed { border-color: color-mix(in oklab, var(--danger) 40%, transparent); background: var(--danger-tint); }
        .ges-perm-item.is-locked { opacity: 0.62; cursor: not-allowed; }
        .ges-pmt-caps-scroll { max-height: 290px; overflow-y: auto; padding-right: 0.2rem; }
        .ges-pmt-caps-head { display: flex; align-items: center; justify-content: space-between; gap: 0.5rem; flex-wrap: wrap; }
        .ges-pmt-lock-icon { color: var(--text-muted); font-size: 0.68rem; margin-left: 0.25rem; }
        .ges-pmt-admin-tag { display: inline-flex; align-items: center; padding: 0.05rem 0.35rem; border-radius: 999px; font-size: 0.64rem; font-weight: 700; background: var(--danger-tint); color: var(--danger); border: 1px solid color-mix(in oklab, var(--danger) 35%, transparent); margin-left: 0.2rem; }
        .ges-pmt-custom-pill { margin-top: 0.2rem; }
        .ges-pmt-denied { padding: 2rem 1rem; display: flex; align-items: center; justify-content: center; }
        .ges-pmt-denied-card {
            max-width: 480px; width: 100%; text-align: center; padding: 1.5rem 1.35rem;
            border-radius: var(--radius-md); border: 1px solid var(--border-subtle);
            background: var(--bg-surface); display: flex; flex-direction: column; align-items: center; gap: 0.6rem;
        }
        .ges-pmt-denied-card > i { font-size: 1.65rem; color: var(--danger); }
        .ges-pmt-denied-card h2 { margin: 0; font-size: 1.05rem; color: var(--text-primary); }
        .ges-pmt-denied-card p { margin: 0; font-size: 0.84rem; line-height: 1.45; color: var(--text-muted); }
        .ges-pmt-unlock-card {
            max-width: 560px;
            border-color: color-mix(in oklab, var(--amber) 55%, var(--border-subtle));
            background: color-mix(in oklab, var(--amber-tint) 65%, var(--bg-surface));
            gap: 0.7rem;
        }
        .ges-pmt-unlock-card > i { color: var(--amber); font-size: 1.85rem; }
        .ges-pmt-denied-detail {
            width: 100%; font-family: var(--font-mono); font-size: 0.74rem; line-height: 1.4;
            padding: 0.45rem 0.65rem; border-radius: var(--radius-sm);
            border: 1px solid var(--border-subtle); background: var(--bg-canvas);
            color: var(--text-muted); word-break: break-word; text-align: left;
        }
        .ges-pmt-unlock-actions { margin-top: 0.25rem; display: flex; justify-content: center; }
        @media (max-width: 760px) {
            .ges-pmt-toolbar { align-items: stretch; }
            .ges-pmt-field { min-width: 100%; }
        }
    `;
    document.head.appendChild(style);
}

// =========================================================================
// Formatting & Data Helpers
// =========================================================================

function formatTs(ts) {
    if (ts === null || ts === undefined || ts === '') return tr('notSet');
    const num = Number(ts);
    let dt;
    if (Number.isFinite(num) && num > 0) {
        dt = new Date(num > 1e11 ? num : num * 1000);
    } else {
        dt = new Date(String(ts));
    }
    return Number.isNaN(dt.getTime()) ? String(ts) : dt.toLocaleString();
}

function formatNumber(value) {
    const n = Number(value);
    return Number.isFinite(n) ? n.toLocaleString() : '0';
}

function formatMaybeNumber(value, fallbackKey = 'notSet') {
    if (value === null || value === undefined || value === '') return tr(fallbackKey);
    const n = Number(value);
    return Number.isFinite(n) ? n.toLocaleString() : String(value);
}

function formatProjectValue(raw) {
    if (Array.isArray(raw)) {
        const items = raw.map(v => String(v || '').trim()).filter(Boolean);
        return items.length ? items.join(', ') : tr('notSet');
    }
    const s = String(raw || '').trim();
    return s || tr('notSet');
}

function parseList(raw) {
    return String(raw || '')
        .split(',')
        .map(item => item.trim())
        .filter(Boolean);
}

function readOptionalNonNegativeInt(raw) {
    const s = String(raw ?? '').trim();
    if (!s) return { ok: true, value: undefined };
    const n = Number(s);
    if (!Number.isFinite(n) || !Number.isInteger(n) || n < 0) {
        return { ok: false, value: undefined };
    }
    return { ok: true, value: n };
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

function normalizeLiveSessionSnapshot(data) {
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
    const toText = (value, fallback = '') => (value === null || value === undefined ? fallback : String(value));
    const toList = (value) => (Array.isArray(value)
        ? value.map(item => String(item)).filter(Boolean)
        : parseList(value));
    const pickList = (keys) => {
        for (const key of keys) {
            if (Array.isArray(src[key])) return src[key];
        }
        return Array.isArray(src.items) ? src.items : [];
    };
    const perUserRaw = pickList(['per_user', 'users']);
    const sessionsRaw = pickList(['sessions', 'calls', 'requests']);
    const upstreamsRaw = pickList(['upstreams', 'queues']);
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
                username: toText(item.username),
                role: toText(item.role),
                project_ids: toList(item.project_ids),
                active_count: activeCount,
                queued_count: queuedCount,
                total_in_flight: item.total_in_flight === undefined || item.total_in_flight === null
                    ? activeCount + queuedCount
                    : toNum(item.total_in_flight),
                max_concurrent_limit: toNullableNum(item.max_concurrent_limit),
                max_queued_limit: toNullableNum(item.max_queued_limit),
                min_interval_ms: toNullableNum(item.min_interval_ms),
                spam_rejected_count: toNum(item.spam_rejected_count),
                client_types: toList(item.client_types)
            };
        }),
        sessions: sessionsRaw.filter(item => item && typeof item === 'object').map(item => ({
            request_id: toText(item.request_id),
            username: toText(item.username),
            role: toText(item.role),
            project_id: toText(item.project_id),
            client_type: toText(item.client_type),
            device_id: toText(item.device_id),
            key_alias: toText(item.key_alias),
            model_alias: toText(item.model_alias),
            upstream_id: toText(item.upstream_id),
            state: toText(item.state, 'queued') || 'queued',
            stream: Boolean(item.stream),
            client_ip: toText(item.client_ip),
            queued_at: item.queued_at ?? null,
            started_at: item.started_at ?? null,
            elapsed_ms: toNullableNum(item.elapsed_ms),
            queue_wait_ms: toNullableNum(item.queue_wait_ms)
        })),
        upstreams: upstreamsRaw.filter(item => item && typeof item === 'object')
    };
}

function formatLiveMs(value) {
    if (value === null || value === undefined || value === '') return tr('notSet');
    const n = Number(value);
    return Number.isFinite(n) ? `${Math.round(n)} ms` : String(value);
}

function liveLimitText(value) {
    if (value === null || value === undefined || value === '') return tr('notSet');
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

function liveSpamPillHtml(count) {
    const n = Number(count);
    const safe = Number.isFinite(n) ? n : 0;
    return `<span class="ges-live-spam-pill${safe === 0 ? ' is-zero' : ''}">${esc(String(safe))}</span>`;
}

function userPath(username, suffix = '') {
    return `/pm/team/users/${encodeURIComponent(String(username || ''))}${suffix}`;
}

function defaultProjectValue() {
    if (state.filters.projectId) return state.filters.projectId;
    if (state.usageProjectId) return state.usageProjectId;
    if (state.presetsProjectId) return state.presetsProjectId;
    const ctxPid = state.projectId;
    if (ctxPid && ctxPid !== 'default' && ctxPid !== '*' && ctxPid !== '__none__') return ctxPid;
    return '';
}

function statusPillHtml(status) {
    const s = String(status || 'active').trim().toLowerCase();
    if (s === 'active') return `<span class="ges-pmt-pill ges-pmt-pill-ok">${esc(tr('statusActive'))}</span>`;
    if (s === 'suspended') return `<span class="ges-pmt-pill ges-pmt-pill-warn">${esc(tr('statusSuspended'))}</span>`;
    if (s === 'disabled') return `<span class="ges-pmt-pill ges-pmt-pill-danger">${esc(tr('statusDisabled'))}</span>`;
    return `<span class="ges-pmt-pill">${esc(s || tr('notSet'))}</span>`;
}

function combineGatewayAuthLogs(audit) {
    const gwLogs = Array.isArray(audit?.gateway_logs) ? audit.gateway_logs : [];
    const authLogs = Array.isArray(audit?.auth_logs) ? audit.auth_logs : [];
    const combined = [
        ...gwLogs.map(row => ({ ...row, _source: 'gateway' })),
        ...authLogs.map(row => ({ ...row, _source: 'auth' }))
    ];
    combined.sort((a, b) => {
        const ta = Number(a.created_at) || 0;
        const tb = Number(b.created_at) || 0;
        return tb - ta;
    });
    return combined;
}

function keyStatusInfo(keyRow) {
    const revoked = Boolean(keyRow?.revoked_at);
    const exp = Number(keyRow?.expires_at);
    const nowSec = Math.floor(Date.now() / 1000);
    const expired = !revoked && Number.isFinite(exp) && exp > 0 && exp <= nowSec;
    return {
        revoked,
        expired,
        active: !revoked && !expired
    };
}

// =========================================================================
// Data Loaders
// =========================================================================

async function loadPresets() {
    if (state.forbidden) return;
    state.loading.presets = true;
    state.errors.presets = '';
    renderMain();
    try {
        const pid = state.presetsProjectId.trim();
        const qs = pid ? `?project_id=${encodeURIComponent(pid)}` : '';
        const data = await PBWorkbench.apiJson(`/pm/team/presets${qs}`);
        const rawRoles = Array.isArray(data?.presets)
            ? data.presets
            : (Array.isArray(data?.roles) ? data.roles : []);
        state.presets = rawRoles
            .filter(role => role && typeof role === 'object')
            .map((role) => {
                const rolePreset = String(role.role_preset || role.role_id || role.id || '').trim();
                return {
                    ...role,
                    role_preset: rolePreset,
                    role_id: String(role.role_id || rolePreset).trim()
                };
            })
            .filter(role => role.role_preset);
        const rawLegacy = Array.isArray(data?.legacy_roles) ? data.legacy_roles : [];
        state.legacyRoles = rawLegacy
            .filter(role => role && typeof role === 'object')
            .map((role) => {
                const rolePreset = String(role.role_preset || role.role_id || role.id || '').trim();
                return {
                    ...role,
                    role_preset: rolePreset,
                    role_id: String(role.role_id || rolePreset).trim(),
                    is_legacy: true
                };
            })
            .filter(role => role.role_preset);
        state.permissionGroups = pmNormalizePermGroups(data?.permission_groups ?? data?.groups ?? []);
        const catalogRaw = data?.permission_catalog ?? data?.catalog ?? data?.permissions_catalog ?? null;
        if (catalogRaw) {
            const normalized = pmNormalizeCatalog(catalogRaw);
            if (normalized.length) state.permissionCatalog = normalized;
        }
        const mcpCatalogRaw = data?.mcp_tool_catalog ?? data?.mcp_tools ?? data?.mcpTools ?? [];
        state.mcpToolCatalog = pmNormalizeMcpCatalog(mcpCatalogRaw);
        if (!state.mcpToolCatalog.length) {
            const discoveredMcp = [];
            state.presets.forEach((preset) => {
                const scope = pmRoleMcpScopeFromRaw(preset.mcp_tools, preset.allowed_tools);
                if (scope.mode === 'custom') discoveredMcp.push(...scope.selected);
            });
            state.mcpToolCatalog = pmNormalizeMcpCatalog(pmUniqueStrings(discoveredMcp));
        }
        state.mcpToolGroups = pmNormalizeMcpGroups(
            data?.mcp_tool_groups ?? data?.mcp_groups ?? data?.mcpGroups ?? []
        );
        state.projectPolicy = data?.project_policy || null;
        if (state.presets.length > 0 && !state.presets.some(p => p.role_preset === state.selectedPreset)) {
            state.selectedPreset = state.presets[0].role_preset || 'developer';
        }
    } catch (err) {
        if (err?.status === 403) {
            setForbidden(err);
            return;
        }
        state.errors.presets = err?.message || tr('errorGeneric');
        state.presets = [];
        state.legacyRoles = [];
        state.projectPolicy = null;
    } finally {
        state.loading.presets = false;
        renderMain();
    }
}

async function loadUsers() {
    if (state.forbidden) return;
    state.loading.users = true;
    state.errors.users = '';
    renderMain();
    try {
        const data = await PBWorkbench.apiJson('/pm/team/users');
        state.users = Array.isArray(data?.users) ? data.users : [];
        if (!state.usageProjectId) {
            for (const u of state.users) {
                const projs = Array.isArray(u?.allowed_projects) ? u.allowed_projects : [];
                const candidate = projs.find(p => p && p !== '*' && p !== '__none__');
                if (candidate) {
                    state.usageProjectId = String(candidate);
                    break;
                }
            }
        }
    } catch (err) {
        if (err?.status === 403) {
            setForbidden(err);
            return;
        }
        state.errors.users = err?.message || tr('errorGeneric');
        state.users = [];
    } finally {
        state.loading.users = false;
        renderMain();
    }
}

async function loadUsage() {
    if (state.forbidden) return;
    const projectId = String(state.usageProjectId || '').trim();
    if (!projectId) {
        state.usage = null;
        state.errors.usage = '';
        renderMain();
        return;
    }
    state.loading.usage = true;
    state.errors.usage = '';
    renderMain();
    try {
        const days = Math.max(1, Math.min(365, Number(state.usageDays) || 7));
        const params = new URLSearchParams({
            project_id: projectId,
            days: String(days)
        });
        state.usage = await PBWorkbench.apiJson(`/pm/team/usage?${params.toString()}`);
    } catch (err) {
        if (err?.status === 403) {
            setForbidden(err);
            return;
        }
        state.errors.usage = err?.message || tr('errorGeneric');
        state.usage = null;
    } finally {
        state.loading.usage = false;
        renderMain();
    }
}

async function loadAudit() {
    if (state.forbidden) return;
    const projectId = String(state.usageProjectId || '').trim();
    if (!projectId) {
        state.audit = null;
        state.errors.audit = '';
        renderMain();
        return;
    }
    state.loading.audit = true;
    state.errors.audit = '';
    renderMain();
    try {
        const limit = Math.max(1, Math.min(500, Number(state.auditLimit) || 100));
        const params = new URLSearchParams({
            project_id: projectId,
            limit: String(limit)
        });
        state.audit = await PBWorkbench.apiJson(`/pm/team/audit-logs?${params.toString()}`);
    } catch (err) {
        if (err?.status === 403) {
            setForbidden(err);
            return;
        }
        state.errors.audit = err?.message || tr('errorGeneric');
        state.audit = null;
    } finally {
        state.loading.audit = false;
        renderMain();
    }
}

function clearLiveRefreshTimer() {
    if (liveRefreshTimer !== null) {
        clearInterval(liveRefreshTimer);
        liveRefreshTimer = null;
    }
}

function isLiveHostActive() {
    if (!hostContainer) return false;
    if (hostContainer.isConnected === false) return false;
    if (hostContainer.classList
        && typeof hostContainer.classList.contains === 'function'
        && !hostContainer.classList.contains('active')) {
        return false;
    }
    return true;
}

function syncLiveRefreshTimer() {
    clearLiveRefreshTimer();
    const ms = Number(state.live.refreshMs) || 0;
    if (!ms || state.forbidden || state.activeTab !== 'live' || !hostContainer) return;
    liveRefreshTimer = setInterval(() => {
        if (!isLiveHostActive() || state.forbidden || state.activeTab !== 'live') {
            clearLiveRefreshTimer();
            return;
        }
        if (!state.live.loading) {
            loadLiveSessions({ silent: true });
        }
    }, ms);
}

function resolveLiveProjectId() {
    return String(
        state.live.projectId
        || state.usageProjectId
        || defaultProjectValue()
        || state.projectId
        || 'default'
    ).trim() || 'default';
}

async function loadLiveSessions({ silent = false } = {}) {
    if (state.forbidden || state.live.loading) return;
    const projectId = resolveLiveProjectId();
    state.live.projectId = projectId;
    state.live.loading = true;
    state.live.error = '';
    if (!silent) renderMain();
    try {
        const params = new URLSearchParams({ project_id: projectId });
        const data = await PBWorkbench.apiJson(`/pm/team/live-sessions?${params.toString()}`);
        if (state.live.projectId === projectId) {
            state.live.data = normalizeLiveSessionSnapshot(data);
            state.live.loadedAt = new Date().toLocaleTimeString();
        }
    } catch (err) {
        if (err?.status === 403) {
            clearLiveRefreshTimer();
            setForbidden(err);
            return;
        }
        if (state.live.projectId === projectId) {
            state.live.error = err?.message || tr('errorGeneric');
            state.live.data = null;
        }
    } finally {
        state.live.loading = false;
        if (!state.forbidden) renderMain();
    }
}

async function cancelLiveCall(requestId) {
    const rid = String(requestId || '').trim();
    if (!rid || state.live.cancellingId) return;
    state.live.cancellingId = rid;
    state.live.error = '';
    renderMain();
    try {
        await PBWorkbench.apiJson(`/pm/team/live-sessions/${encodeURIComponent(rid)}/cancel`, {
            method: 'POST'
        });
        PBWorkbench.showToast(tr('liveCancelled'), 'success', 2800);
        await loadLiveSessions({ silent: true });
    } catch (err) {
        if (err?.status === 403) {
            clearLiveRefreshTimer();
            setForbidden(err);
            return;
        }
        PBWorkbench.showToast(err?.message || tr('errorGeneric'), 'error');
    } finally {
        state.live.cancellingId = '';
        if (!state.forbidden) renderMain();
    }
}

async function loadKeys(username) {
    if (!username || state.keys.username !== username) return;
    state.keys.loading = true;
    state.keys.error = '';
    renderKeysDrawer();
    try {
        const data = await PBWorkbench.apiJson(userPath(username, '/keys'));
        if (!state.keys.open || state.keys.username !== username) return;
        state.keys.gateway_keys = Array.isArray(data?.gateway_keys) ? data.gateway_keys : [];
        state.keys.api_keys = Array.isArray(data?.api_keys) ? data.api_keys : [];
    } catch (err) {
        if (!state.keys.open || state.keys.username !== username) return;
        if (err?.status === 403) {
            const msg = formatForbiddenMessage(err);
            state.keys.error = msg;
            PBWorkbench.showToast(msg, 'warning');
        } else {
            state.keys.error = err?.message || tr('errorGeneric');
        }
    } finally {
        if (state.keys.username === username) {
            state.keys.loading = false;
            if (state.keys.open) renderKeysDrawer();
        }
    }
}

// =========================================================================
// Forbidden / Main Render
// =========================================================================

function isSeedTokenBlockDetail(detail) {
    return /default[_\s]+seed[_\s]+token|rotate.*token/i.test(String(detail || ''));
}

function isSeedTokenBlocked() {
    const acct = PBWorkbench && typeof PBWorkbench.getAccount === 'function'
        ? PBWorkbench.getAccount()
        : null;
    return Boolean(acct?.has_default_token) || isSeedTokenBlockDetail(state.forbiddenDetail);
}

function formatForbiddenMessage(err) {
    const detail = String(err?.message || '').trim();
    if (isSeedTokenBlockDetail(detail)) return detail;
    return tr('accessDenied');
}

async function triggerSeedTokenUnlock() {
    if (state.unlocking) return;
    const rotateFn = (typeof window !== 'undefined' && typeof window.PBWorkbench?.rotateDefaultAdminToken === 'function'
        ? window.PBWorkbench.rotateDefaultAdminToken
        : (typeof PBWorkbench?.rotateDefaultAdminToken === 'function' ? PBWorkbench.rotateDefaultAdminToken : null));
    if (!rotateFn) {
        PBWorkbench.showToast(tr('errorGeneric'), 'error');
        return;
    }
    state.unlocking = true;
    renderMain();
    try {
        await rotateFn();
    } finally {
        state.unlocking = false;
        if (state.forbidden) renderMain();
    }
}

function setForbidden(err = null) {
    state.forbidden = true;
    const nextDetail = String(err?.detail || err?.message || '').trim();
    if (nextDetail && (!state.forbiddenDetail || isSeedTokenBlockDetail(nextDetail))) {
        state.forbiddenDetail = nextDetail;
    }
    clearLiveRefreshTimer();
    if (state.modal) {
        const dlg = typeof document !== 'undefined' ? document.getElementById(MODAL_ID) : null;
        state.modal = null;
        if (dlg) {
            if (dlg.open) dlg.close();
            dlg.innerHTML = '';
        }
    }
    if (state.keys.open) {
        closeKeysDrawer();
    }
    renderMain();
}

function renderForbiddenHtml() {
    const detailText = String(state.forbiddenDetail || '').trim();
    if (isSeedTokenBlocked()) {
        const busyAttr = state.unlocking ? 'disabled' : '';
        const ctaIcon = state.unlocking ? 'fa-spinner fa-spin' : 'fa-rotate';
        const ctaLabel = state.unlocking ? tr('seedUnlockBusy') : tr('seedUnlockCta');
        return `
            <section class="ges-pmt-shell ges-pmt-denied" role="alert">
                <div class="ges-pmt-denied-card ges-pmt-unlock-card">
                    <i class="fa-solid fa-shield-halved" aria-hidden="true"></i>
                    <h2>${esc(tr('seedUnlockTitle'))}</h2>
                    <p>${esc(tr('seedUnlockBody'))}</p>
                    ${detailText ? `<div class="ges-pmt-denied-detail"><strong>${esc(tr('seedUnlockDetailLabel'))}</strong> ${esc(detailText)}</div>` : ''}
                    <div class="ges-pmt-unlock-actions">
                        <button type="button" class="ges-pmt-btn ges-pmt-btn-primary" id="ges-pmt-rotate-seed-btn" data-ges-pmt-action="rotate-seed-token" ${busyAttr}>
                            <i class="fa-solid ${ctaIcon}" aria-hidden="true"></i> ${esc(ctaLabel)}
                        </button>
                    </div>
                </div>
            </section>
        `;
    }
    return `
        <section class="ges-pmt-shell ges-pmt-denied" role="alert">
            <div class="ges-pmt-denied-card">
                <i class="fa-solid fa-ban" aria-hidden="true"></i>
                <h2>${esc(tr('accessDenied'))}</h2>
                ${detailText && detailText !== tr('accessDenied') ? `<div class="ges-pmt-denied-detail">${esc(detailText)}</div>` : ''}
            </div>
        </section>
    `;
}

function errorHtml(message) {
    if (!message) return '';
    return `<div class="ges-pmt-alert-err">${esc(message)}</div>`;
}

function loadingHtml() {
    return `<div class="ges-pmt-placeholder"><i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> ${esc(tr('loading'))}</div>`;
}

function renderPolicyCeilingHtml(policy) {
    if (!policy) {
        return `<div class="ges-pmt-alert-info">${esc(tr('noPolicy'))}</div>`;
    }
    const modelsVal = policy.allow_all_models
        ? '*'
        : (Array.isArray(policy.allowed_models) && policy.allowed_models.length
            ? policy.allowed_models.join(', ')
            : tr('notSet'));
    const items = [
        { label: tr('maxRpm'), value: formatMaybeNumber(policy.max_rpm_limit, 'unlimited') },
        { label: tr('maxTpm'), value: formatMaybeNumber(policy.max_tpm_limit, 'unlimited') },
        { label: tr('maxDaily'), value: formatMaybeNumber(policy.max_daily_token_limit, 'unlimited') },
        { label: tr('maxConcurrent'), value: formatMaybeNumber(policy.max_concurrent_requests, 'unlimited') },
        { label: tr('maxKeyTtl'), value: formatMaybeNumber(policy.max_key_ttl_days, 'unlimited') },
        { label: tr('allowedModels'), value: modelsVal }
    ];
    return `
        <div class="ges-pmt-policy-card">
            <div style="display:flex;align-items:center;gap:0.5rem;flex-wrap:wrap;">
                <h4 class="ges-pmt-section-title"><i class="fa-solid fa-shield-halved" aria-hidden="true" style="color:var(--brand);"></i> ${esc(tr('policyCeiling'))}</h4>
                <span class="ges-pmt-pill ges-pmt-pill-info"><code>${esc(policy.project_id || tr('notSet'))}</code></span>
            </div>
            <div class="ges-pmt-policy-grid">
                ${items.map(it => `
                    <div class="ges-pmt-policy-item">
                        <span class="ges-pmt-policy-label">${esc(it.label)}</span>
                        <span class="ges-pmt-policy-value">${esc(it.value)}</span>
                    </div>
                `).join('')}
            </div>
        </div>
    `;
}

function renderCeilingInlineHtml(policy) {
    if (!policy) return '';
    const bits = [
        `${tr('maxRpm')}: ${formatMaybeNumber(policy.max_rpm_limit, 'unlimited')}`,
        `${tr('maxTpm')}: ${formatMaybeNumber(policy.max_tpm_limit, 'unlimited')}`,
        `${tr('maxDaily')}: ${formatMaybeNumber(policy.max_daily_token_limit, 'unlimited')}`,
        `${tr('maxConcurrent')}: ${formatMaybeNumber(policy.max_concurrent_requests, 'unlimited')}`,
        `${tr('maxKeyTtl')}: ${formatMaybeNumber(policy.max_key_ttl_days, 'unlimited')}`
    ];
    return `
        <div class="ges-pmt-hint" style="border-top:1px solid var(--border-subtle);padding-top:0.4rem;">
            <i class="fa-solid fa-shield-halved" aria-hidden="true"></i> ${esc(tr('policyCeiling'))}: ${esc(bits.join(' · '))}
        </div>
    `;
}

function renderPresetsPanelHtml() {
    const presets = Array.isArray(state.presets) ? state.presets : [];
    const legacyRoles = isAdminAccount() && Array.isArray(state.legacyRoles) ? state.legacyRoles : [];
    const policy = state.projectPolicy;
    const isAdmin = isAdminAccount();
    const cardsHtml = presets.length === 0
        ? `<div class="ges-pmt-placeholder">${esc(state.loading.presets ? tr('loading') : tr('empty'))}</div>`
        : presets.map(preset => {
            const name = String(preset.role_preset || '').trim().toLowerCase();
            const caps = Array.isArray(preset.capabilities) ? preset.capabilities : [];
            const selected = name === state.selectedPreset;
            const label = presetCardLabel(preset);
            const isCustomRole = preset.is_system === false
                || preset.custom === true
                || preset.is_custom === true;
            const creatableByPm = preset.creatable_by_pm === true
                || preset.creatable_by === true
                || (Array.isArray(preset.creatable_by) && preset.creatable_by.includes('pm'));
            const llmBadge = preset.llm_enabled
                ? `<span class="ges-pmt-pill ges-pmt-pill-ok">${esc(tr('llmEnabled'))}</span>`
                : `<span class="ges-pmt-pill ges-pmt-pill-warn">${esc(tr('llmDisabled'))}</span>`;
            const adminActionsHtml = isAdmin
                ? `<div class="ges-pmt-preset-actions">
                        <button type="button" class="ges-pmt-btn ges-pmt-btn-sm" data-ges-pmt-action="edit-role" data-role-id="${esc(name)}">
                            <i class="fa-solid fa-pen-to-square" aria-hidden="true"></i> ${esc(tr('rolePresetEdit'))}
                        </button>
                        ${isCustomRole ? `
                        <button type="button" class="ges-pmt-btn ges-pmt-btn-sm ges-pmt-btn-danger" data-ges-pmt-action="delete-role" data-role-id="${esc(name)}">
                            <i class="fa-solid fa-trash" aria-hidden="true"></i> ${esc(tr('rolePresetDelete'))}
                        </button>` : ''}
                    </div>`
                : '';
            return `
                <div class="ges-pmt-preset-card-wrap">
                    <button type="button" class="ges-pmt-preset-card ${selected ? 'is-selected' : ''}"
                        data-ges-pmt-action="preset-card" data-preset="${esc(name)}"
                        aria-label="${esc(tr('presetCardHint'))}: ${esc(label)}">
                        <div class="ges-pmt-preset-head">
                            <span class="ges-pmt-preset-title">
                                <i class="fa-solid ${esc(presetIcon(name))}" aria-hidden="true" style="color:var(--brand);"></i>
                                ${esc(label)}
                            </span>
                            ${llmBadge}
                        </div>
                        ${presetDescription(preset) ? `<div class="ges-pmt-hint">${esc(presetDescription(preset))}</div>` : ''}
                        <div style="display:flex;align-items:center;gap:0.35rem;flex-wrap:wrap;">
                            <span class="ges-pmt-chip">${esc(String(preset.role_preset || ''))}</span>
                            <span class="ges-pmt-pill">${esc(tr('baseRole'))}: ${esc(String(preset.base_role || tr('notSet')))}</span>
                            ${isCustomRole ? `<span class="ges-badge-custom">${esc(tr('customRole'))}</span>` : `<span class="ges-badge-system">${esc(tr('systemRole'))}</span>`}
                            ${creatableByPm ? `<span class="ges-pmt-pill ges-pmt-pill-info">${esc(tr('creatableByPm'))}</span>` : ''}
                            ${pmPresetMcpBadgeHtml(preset)}
                        </div>
                        <div>
                            <div class="ges-pmt-policy-label" style="margin-bottom:0.25rem;">${esc(tr('capabilities'))} (${esc(caps.length)})</div>
                            <div class="ges-pmt-chip-row">
                                ${caps.length ? caps.map(cap => `<span class="ges-pmt-chip">${esc(cap)}</span>`).join('') : `<span class="ges-pmt-hint">${esc(tr('notSet'))}</span>`}
                            </div>
                        </div>
                        ${renderCeilingInlineHtml(policy)}
                        <div class="ges-pmt-hint">
                            <i class="fa-solid fa-bolt" aria-hidden="true"></i> ${esc(tr('presetCardHint'))}
                        </div>
                    </button>
                    ${adminActionsHtml}
                </div>
            `;
        }).join('');

    const legacySectionHtml = legacyRoles.length === 0 ? '' : `
        <div class="ges-pmt-legacy-section">
            <div>
                <h4 class="ges-pmt-section-title"><i class="fa-solid fa-box-archive" aria-hidden="true" style="color:var(--text-muted);"></i> ${esc(tr('legacyRolesHeading'))}</h4>
                <p class="ges-pmt-hint" style="margin:0.15rem 0 0 0;">${esc(tr('legacyRolesHint'))}</p>
            </div>
            <div class="ges-pmt-preset-grid">
                ${legacyRoles.map((role) => {
                    const name = String(role.role_preset || role.role_id || '').trim().toLowerCase();
                    const caps = Array.isArray(role.capabilities) ? role.capabilities : [];
                    return `
                        <div class="ges-pmt-card">
                            <div class="ges-pmt-preset-head">
                                <span class="ges-pmt-preset-title">
                                    <i class="fa-solid ${esc(presetIcon(name))}" aria-hidden="true" style="color:var(--text-muted);"></i>
                                    ${esc(presetCardLabel(role))}
                                </span>
                                <span class="ges-pmt-pill ges-pmt-pill-warn">${esc(tr('legacyBadge'))}</span>
                            </div>
                            ${presetDescription(role) ? `<div class="ges-pmt-hint">${esc(presetDescription(role))}</div>` : ''}
                            <div style="display:flex;align-items:center;gap:0.35rem;flex-wrap:wrap;">
                                <span class="ges-pmt-chip">${esc(name)}</span>
                                <span class="ges-pmt-pill">${esc(tr('baseRole'))}: ${esc(String(role.base_role || tr('notSet')))}</span>
                                <span class="ges-pmt-pill ges-pmt-pill-danger">${esc(tr('llmDisabled'))}</span>
                                ${pmPresetMcpBadgeHtml(role)}
                            </div>
                            <div class="ges-pmt-chip-row">
                                ${caps.length ? caps.map(cap => `<span class="ges-pmt-chip">${esc(cap)}</span>`).join('') : `<span class="ges-pmt-hint">${esc(tr('notSet'))}</span>`}
                            </div>
                        </div>
                    `;
                }).join('')}
            </div>
        </div>
    `;

    return `
        <div class="ges-pmt-panel">
            <div style="display:flex;align-items:flex-start;justify-content:space-between;gap:0.75rem;flex-wrap:wrap;">
                <div>
                    <h3 class="ges-pmt-section-title">${esc(tr('presetsHeading'))}</h3>
                    <p class="description-text" style="margin:0.2rem 0 0 0;">${esc(tr('presetsHint'))}</p>
                </div>
                <div style="display:flex;align-items:flex-end;gap:0.5rem;flex-wrap:wrap;">
                    ${isAdmin ? `
                    <button type="button" class="ges-pmt-btn ges-pmt-btn-primary ges-pmt-btn-sm" data-ges-pmt-action="create-role">
                        <i class="fa-solid fa-plus" aria-hidden="true"></i> ${esc(tr('rolePresetCreate'))}
                    </button>
                    <button type="button" class="ges-pmt-btn ges-pmt-btn-sm" data-ges-pmt-action="reset-roles">
                        <i class="fa-solid fa-rotate-left" aria-hidden="true"></i> ${esc(tr('rolePresetResetDefaults'))}
                    </button>
                    ` : ''}
                    <form id="ges-pmt-presets-form" class="ges-pmt-toolbar" style="padding:0.55rem 0.65rem;">
                        <div class="ges-pmt-field">
                            <label for="ges-pmt-presets-project">${esc(tr('presetsProject'))}</label>
                            <input id="ges-pmt-presets-project" class="ges-pmt-input" type="text"
                                value="${esc(state.presetsProjectId)}" placeholder="${esc(tr('project'))}" autocomplete="off" />
                        </div>
                        <button type="submit" class="ges-pmt-btn ges-pmt-btn-primary ges-pmt-btn-sm">
                            <i class="fa-solid fa-arrows-rotate" aria-hidden="true"></i> ${esc(tr('loadPresets'))}
                        </button>
                    </form>
                </div>
            </div>
            ${errorHtml(state.errors.presets)}
            ${state.loading.presets && presets.length === 0 ? loadingHtml() : renderPolicyCeilingHtml(policy)}
            <div class="ges-pmt-preset-grid">${cardsHtml}</div>
            ${legacySectionHtml}
        </div>
    `;
}

function filterUsers() {
    const f = state.filters;
    const projectFilter = String(f.projectId || '').trim();
    const statusFilter = String(f.status || '').trim().toLowerCase();
    const presetFilter = String(f.preset || '').trim().toLowerCase();
    return (Array.isArray(state.users) ? state.users : []).filter(user => {
        const status = String(user?.status || 'active').trim().toLowerCase();
        if (statusFilter && status !== statusFilter) return false;
        const preset = String(user?.role_preset || '').trim().toLowerCase();
        if (presetFilter && preset !== presetFilter) return false;
        if (projectFilter) {
            const projects = Array.isArray(user?.allowed_projects)
                ? user.allowed_projects.map(p => String(p || '').trim())
                : parseList(user?.allowed_projects);
            const primary = String(user?.primary_project_id || '').trim();
            if (!projects.includes(projectFilter) && primary !== projectFilter) return false;
        }
        return true;
    });
}

function renderQuotaCell(user) {
    const lp = user?.llm_policy || null;
    if (!lp) return `<span class="ges-pmt-hint">${esc(tr('notSet'))}</span>`;
    const parts = [
        `${tr('rpm')}: ${formatMaybeNumber(lp.rpm_limit)}`,
        `${tr('tpm')}: ${formatMaybeNumber(lp.tpm_limit)}`,
        `${tr('daily')}: ${formatMaybeNumber(lp.daily_token_limit)}`,
        `${tr('concurrent')}: ${formatMaybeNumber(lp.max_concurrent_requests)}`
    ];
    const models = Array.isArray(lp.allowed_models) && lp.allowed_models.length
        ? lp.allowed_models.join(', ')
        : '';
    return `
        <div class="ges-pmt-hint">${esc(parts.join(' · '))}</div>
        ${models ? `<div class="ges-pmt-mono" style="margin-top:0.2rem;">${esc(tr('models'))}: ${esc(models)}</div>` : ''}
        <div style="margin-top:0.2rem;">
            <span class="ges-pmt-pill ${lp.llm_enabled ? 'ges-pmt-pill-ok' : 'ges-pmt-pill-warn'}">
                ${esc(lp.llm_enabled ? tr('llmEnabled') : tr('llmDisabled'))}
            </span>
        </div>
    `;
}

async function loadProjectMemberships(projectIdOverride = '') {
    if (state.membershipRestrictedRole) return;
    const pid = String(projectIdOverride || state.memberships.projectId || defaultProjectValue() || '').trim();
    state.memberships.projectId = pid;
    if (!pid || pid === 'default' || pid === '*' || pid === '__none__') {
        state.memberships.items = [];
        state.memberships.error = '';
        renderMain();
        return;
    }
    state.memberships.loading = true;
    state.memberships.error = '';
    renderMain();
    try {
        const data = await PBWorkbench.apiJson(`/pm/team/projects/${encodeURIComponent(pid)}/memberships`);
        if (state.memberships.projectId === pid) {
            state.memberships.items = Array.isArray(data?.memberships) ? data.memberships : [];
        }
    } catch (err) {
        if (state.memberships.projectId === pid) {
            state.memberships.items = [];
            state.memberships.error = err?.status === 403
                ? formatForbiddenMessage(err)
                : (err?.message || tr('errorGeneric'));
        }
    } finally {
        state.memberships.loading = false;
        renderMain();
    }
}

async function saveProjectMembership(username, membershipRole) {
    const pid = String(state.memberships.projectId || defaultProjectValue() || '').trim();
    const uname = String(username || '').trim();
    const mrole = String(membershipRole || 'kb_reader').trim().toLowerCase();
    if (!pid || pid === 'default') {
        state.memberships.error = tr('memNeedProject');
        renderMain();
        return;
    }
    if (!uname) {
        state.memberships.error = tr('memNeedUsername');
        renderMain();
        return;
    }
    state.memberships.savingUser = uname;
    state.memberships.error = '';
    renderMain();
    try {
        await PBWorkbench.apiJson(
            `/pm/team/projects/${encodeURIComponent(pid)}/memberships/${encodeURIComponent(uname)}`,
            {
                method: 'PUT',
                headers: JSON_HEADERS,
                body: JSON.stringify({ membership_role: mrole })
            }
        );
        PBWorkbench.showToast(tr('memSaved', { username: uname, role: membershipRoleLabel(mrole) }), 'success', 3200);
        state.memberships.form.username = '';
        state.memberships.form.membership_role = 'kb_reader';
        await loadProjectMemberships(pid);
        if (!isLeadOnlyActor(pid)) {
            await loadUsers();
        }
    } catch (err) {
        const msg = err?.status === 403 ? formatForbiddenMessage(err) : (err?.message || tr('errorGeneric'));
        state.memberships.error = msg;
        PBWorkbench.showToast(msg, 'error');
    } finally {
        state.memberships.savingUser = '';
        renderMain();
    }
}

async function revokeProjectMembership(username) {
    const pid = String(state.memberships.projectId || defaultProjectValue() || '').trim();
    const uname = String(username || '').trim();
    if (!pid || !uname || state.memberships.savingUser) return;
    state.memberships.savingUser = uname;
    state.memberships.error = '';
    renderMain();
    try {
        await PBWorkbench.apiJson(
            `/pm/team/projects/${encodeURIComponent(pid)}/memberships/${encodeURIComponent(uname)}`,
            { method: 'DELETE' }
        );
        PBWorkbench.showToast(tr('memRevoked', { username: uname }), 'success', 3200);
        await loadProjectMemberships(pid);
        if (!isLeadOnlyActor(pid)) {
            await loadUsers();
        }
    } catch (err) {
        const msg = err?.status === 403 ? formatForbiddenMessage(err) : (err?.message || tr('errorGeneric'));
        state.memberships.error = msg;
        PBWorkbench.showToast(msg, 'error');
    } finally {
        state.memberships.savingUser = '';
        renderMain();
    }
}

function renderMembershipRestrictedHtml() {
    const mrole = state.membershipRestrictedRole;
    const pid = state.projectId || 'default';
    const msg = mrole === 'doc_reader'
        ? tr('memRestrictedDoc', { project: pid })
        : tr('memRestrictedKb', { project: pid });
    return `
        <section class="ges-pmt-shell ges-pmt-denied" role="alert">
            <div class="ges-pmt-denied-card">
                <i class="fa-solid fa-ban" aria-hidden="true"></i>
                <h2>${esc(tr('memRestrictedTitle'))}</h2>
                <div class="ges-pmt-denied-detail">${esc(msg)}</div>
            </div>
        </section>
    `;
}

function renderMembershipsPanelHtml() {
    const pid = String(state.memberships.projectId || defaultProjectValue() || '').trim();
    const actor = PBWorkbench.getAccount();
    const actorName = String(actor?.username || '').trim().toLowerCase();
    const isAdmin = isAdminAccount();
    const canGrantLead = isAdmin || getActorCapabilitySet().has('iam:manage_team');
    const items = Array.isArray(state.memberships.items) ? state.memberships.items : [];
    const datalistOptions = (Array.isArray(state.users) ? state.users : [])
        .map(u => `<option value="${esc(String(u.username || ''))}">${esc(String(u.display_name || ''))}</option>`)
        .join('');

    const rowsHtml = items.length === 0
        ? `<tr><td colspan="5"><div class="ges-pmt-placeholder">${esc(pid ? tr('memEmpty') : tr('memSelectProject'))}</div></td></tr>`
        : items.map(entry => {
            const uname = String(entry?.username || '');
            const displayName = String(entry?.display_name || '').trim();
            const preset = String(entry?.role_preset || '').trim().toLowerCase();
            const mrole = String(entry?.membership_role || 'member').trim().toLowerCase();
            const targetIsAdmin = String(entry?.role || '').trim().toLowerCase() === 'admin';
            const isSelf = actorName && uname.toLowerCase() === actorName;
            const locked = !isAdmin && (targetIsAdmin || isSelf || (!canGrantLead && preset === 'pm'));
            const isBusy = state.memberships.savingUser === uname;
            const grantedBy = String(entry?.granted_by || '—');
            const updatedAt = entry?.updated_at ? formatTs(entry.updated_at) : '';
            const isCross = Boolean(entry?.is_cross_project);
            return `
                <tr>
                    <td>
                        <div class="ges-pmt-mono" style="font-weight:700;">${esc(uname)}</div>
                        ${displayName ? `<div class="ges-pmt-hint">${esc(displayName)}</div>` : ''}
                        ${isCross ? `<span class="ges-pmt-pill ges-pmt-pill-info" style="margin-top:0.2rem;">${esc(tr('memCrossProjectTag'))}</span>` : ''}
                    </td>
                    <td>
                        <span class="ges-pmt-pill">${esc(presetDisplay(preset || 'developer'))}</span>
                    </td>
                    <td>
                        <select class="ges-pmt-select" data-ges-pmt-mem-role-select="true"
                            data-username="${esc(uname)}" ${locked || isBusy ? 'disabled' : ''}
                            title="${locked ? esc(tr('memProtectedRow')) : ''}">
                            ${renderMembershipRoleOptionsHtml(mrole, { allowLead: canGrantLead || mrole === 'lead' })}
                        </select>
                        <div class="ges-pmt-hint" style="margin-top:0.2rem;">
                            <span class="ges-pmt-pill ${esc(membershipRolePillClass(mrole))}">${esc(membershipRoleLabel(mrole))}</span>
                        </div>
                    </td>
                    <td>
                        <div class="ges-pmt-mono">${esc(grantedBy)}</div>
                        ${updatedAt ? `<div class="ges-pmt-hint">${esc(updatedAt)}</div>` : ''}
                    </td>
                    <td>
                        <button type="button" class="ges-pmt-btn ges-pmt-btn-sm ges-pmt-btn-danger"
                            data-ges-pmt-action="revoke-membership" data-username="${esc(uname)}"
                            ${locked || isBusy ? 'disabled' : ''}
                            title="${locked ? esc(tr('memProtectedRow')) : ''}">
                            <i class="fa-solid fa-trash-can" aria-hidden="true"></i> ${esc(tr('memRevokeBtn'))}
                        </button>
                    </td>
                </tr>
            `;
        }).join('');

    return `
        <div class="ges-pmt-panel">
            <div class="ges-pmt-card">
                <h3 class="ges-pmt-section-title"><i class="fa-solid fa-share-nodes" aria-hidden="true"></i> ${esc(tr('memHeading'))}</h3>
                <p class="ges-pmt-hint" style="margin:0;">${esc(tr('memHint'))}</p>
                <div class="ges-pmt-chip-row" style="margin-top:0.25rem;">
                    <span class="ges-pmt-pill ges-pmt-pill-ok" title="${esc(tr('memRoleLeadDesc'))}">${esc(tr('memRoleLead'))}</span>
                    <span class="ges-pmt-pill" title="${esc(tr('memRoleMemberDesc'))}">${esc(tr('memRoleMember'))}</span>
                    <span class="ges-pmt-pill ges-pmt-pill-info" title="${esc(tr('memRoleKbReaderDesc'))}">${esc(tr('memRoleKbReader'))}</span>
                    <span class="ges-pmt-pill ges-pmt-pill-warn" title="${esc(tr('memRoleDocReaderDesc'))}">${esc(tr('memRoleDocReader'))}</span>
                </div>
            </div>

            <form id="ges-pmt-mem-project-form" class="ges-pmt-toolbar">
                <div class="ges-pmt-field">
                    <label for="ges-pmt-mem-project">${esc(tr('memProjectLabel'))}</label>
                    <input id="ges-pmt-mem-project" class="ges-pmt-input ges-pmt-mono" type="text"
                        value="${esc(pid)}" placeholder="${esc(tr('memProjectPlaceholder'))}" autocomplete="off" />
                </div>
                <button type="submit" class="ges-pmt-btn ges-pmt-btn-sm">
                    <i class="fa-solid fa-rotate" aria-hidden="true"></i> ${esc(tr('memLoadBtn'))}
                </button>
            </form>

            <form id="ges-pmt-mem-grant-form" class="ges-pmt-card">
                <h4 class="ges-pmt-section-title">${esc(tr('memGrantTitle'))}</h4>
                <div class="ges-pmt-form-grid">
                    <div class="ges-pmt-field">
                        <label for="ges-pmt-mem-username">${esc(tr('memUsernameLabel'))}</label>
                        <input id="ges-pmt-mem-username" class="ges-pmt-input ges-pmt-mono" type="text"
                            list="ges-pmt-mem-user-list" value="${esc(state.memberships.form.username)}"
                            placeholder="${esc(tr('memUsernamePlaceholder'))}" autocomplete="off" required />
                        <datalist id="ges-pmt-mem-user-list">${datalistOptions}</datalist>
                    </div>
                    <div class="ges-pmt-field">
                        <label for="ges-pmt-mem-role">${esc(tr('memRoleLabel'))}</label>
                        <select id="ges-pmt-mem-role" class="ges-pmt-select">
                            ${renderMembershipRoleOptionsHtml(state.memberships.form.membership_role || 'kb_reader', { allowLead: canGrantLead })}
                        </select>
                    </div>
                </div>
                <div class="ges-pmt-hint">${esc(tr('memRoleKbReaderDesc'))}</div>
                <div class="ges-pmt-form-actions">
                    <button type="submit" class="ges-pmt-btn ges-pmt-btn-primary ges-pmt-btn-sm" ${state.memberships.savingUser ? 'disabled' : ''}>
                        <i class="fa-solid fa-user-plus" aria-hidden="true"></i> ${esc(tr('memGrantBtn'))}
                    </button>
                </div>
            </form>

            ${errorHtml(state.memberships.error)}
            ${state.memberships.loading && items.length === 0 ? loadingHtml() : `
                <div class="ges-pmt-table-wrap">
                    <table class="ges-pmt-table">
                        <thead>
                            <tr>
                                <th>${esc(tr('memColUser'))}</th>
                                <th>${esc(tr('memColPreset'))}</th>
                                <th>${esc(tr('memColRole'))}</th>
                                <th>${esc(tr('memColGranted'))}</th>
                                <th>${esc(tr('memColActions'))}</th>
                            </tr>
                        </thead>
                        <tbody>${rowsHtml}</tbody>
                    </table>
                </div>
            `}
        </div>
    `;
}

function renderDirectoryPanelHtml() {
    const presetOptions = Array.from(new Set([
        ...(state.presets || []).map(p => p.role_preset).filter(Boolean),
        ...(isAdminAccount() ? (state.legacyRoles || []).map(p => p.role_preset).filter(Boolean) : []),
        ...state.users.map(u => u.role_preset).filter(Boolean),
        ...FALLBACK_PRESETS
    ]));
    const filtered = filterUsers();
    const rowsHtml = filtered.length === 0
        ? `<tr><td colspan="7"><div class="ges-pmt-placeholder">${esc(tr('noUsers'))}</div></td></tr>`
        : filtered.map(user => {
            const username = String(user?.username || '');
            const displayName = String(user?.display_name || '').trim();
            const email = String(user?.email || '').trim();
            const preset = String(user?.role_preset || '').trim().toLowerCase();
            const status = String(user?.status || 'active').trim().toLowerCase();
            const projects = Array.isArray(user?.allowed_projects) ? user.allowed_projects : parseList(user?.allowed_projects);
            const externalCount = Number(user?.external_projects_count) || 0;
            const canManage = Boolean(user?.can_manage);
            const toggleTarget = status === 'active' ? 'suspended' : 'active';
            const toggleLabel = status === 'active'
                ? tr('suspend')
                : (status === 'disabled' ? tr('reactivateAdmin') : tr('activate'));
            const toggleIcon = status === 'active' ? 'fa-user-lock' : 'fa-user-check';
            const disabled = !canManage ? 'disabled' : '';
            const offboardDisabled = (!canManage || status === 'disabled') ? 'disabled' : '';
            return `
                <tr class="${status === 'disabled' ? 'is-muted' : ''}">
                    <td>
                        <div class="ges-pmt-mono" style="font-weight:700;">${esc(username)}</div>
                        ${user.managed_by ? `<div class="ges-pmt-hint">managed_by: ${esc(user.managed_by)}</div>` : ''}
                    </td>
                    <td>
                        <div>${esc(displayName || tr('notSet'))}</div>
                        <div class="ges-pmt-hint">${esc(email || tr('notSet'))}</div>
                    </td>
                    <td>
                        <span class="ges-pmt-pill">${esc(presetDisplay(preset))}</span>
                        <div class="ges-pmt-hint" style="margin-top:0.2rem;">${esc(preset || tr('notSet'))}</div>
                        ${user.is_customized ? (() => {
                            const addedList = Array.isArray(user.added_capabilities) ? user.added_capabilities : [];
                            const removedList = Array.isArray(user.removed_capabilities) ? user.removed_capabilities : [];
                            const tooltip = tr('customBadgeTooltip', {
                                added: addedList.length ? addedList.join(', ') : '0',
                                removed: removedList.length ? removedList.join(', ') : '0'
                            });
                            return `<div class="ges-pmt-custom-pill"><span class="ges-badge-custom" title="${esc(tooltip)}">${esc(tr('customBadge', { added: addedList.length, removed: removedList.length }))}</span></div>`;
                        })() : ''}
                    </td>
                    <td>${statusPillHtml(status)}</td>
                    <td>
                        <div class="ges-pmt-mono">${esc(formatProjectValue(projects))}</div>
                        ${user.primary_project_id ? `<div class="ges-pmt-hint">${esc(tr('primary'))}: ${esc(user.primary_project_id)}</div>` : ''}
                        ${user.project_memberships && typeof user.project_memberships === 'object' && Object.keys(user.project_memberships).length > 0 ? (() => {
                            const entries = Object.entries(user.project_memberships);
                            const badges = entries.map(([mpid, mrole]) => (
                                `<span class="ges-pmt-pill ${esc(membershipRolePillClass(mrole))}" title="${esc(membershipRoleLabel(mrole))}">${esc(mpid)}: ${esc(String(mrole || 'member'))}</span>`
                            )).join('');
                            return `<div class="ges-pmt-chip-row" style="margin-top:0.25rem;" aria-label="${esc(tr('memColScopeLabel'))}">${badges}</div>`;
                        })() : ''}
                        ${externalCount > 0 ? `<div class="ges-pmt-hint">+${esc(externalCount)} ${esc(tr('externalProjects'))}</div>` : ''}
                    </td>
                    <td>${renderQuotaCell(user)}</td>
                    <td>
                        <div class="ges-pmt-actions-cell">
                            <button type="button" class="ges-pmt-btn ges-pmt-btn-sm" data-ges-pmt-action="edit-user"
                                data-username="${esc(username)}" ${disabled}>
                                <i class="fa-solid fa-pen-to-square" aria-hidden="true"></i> ${esc(tr('editUser'))}
                            </button>
                            <button type="button" class="ges-pmt-btn ges-pmt-btn-sm" data-ges-pmt-action="toggle-status"
                                data-username="${esc(username)}" data-status="${esc(toggleTarget)}" ${disabled}>
                                <i class="fa-solid ${esc(toggleIcon)}" aria-hidden="true"></i> ${esc(toggleLabel)}
                            </button>
                            <button type="button" class="ges-pmt-btn ges-pmt-btn-sm" data-ges-pmt-action="reset-password"
                                data-username="${esc(username)}" ${disabled}>
                                <i class="fa-solid fa-key" aria-hidden="true"></i> ${esc(tr('resetPassword'))}
                            </button>
                            <button type="button" class="ges-pmt-btn ges-pmt-btn-sm" data-ges-pmt-action="open-permissions"
                                data-username="${esc(username)}" ${disabled}>
                                <i class="fa-solid fa-user-shield" aria-hidden="true"></i> ${esc(tr('permissions'))}
                            </button>
                            <button type="button" class="ges-pmt-btn ges-pmt-btn-sm" data-ges-pmt-action="open-keys"
                                data-username="${esc(username)}" ${disabled}>
                                <i class="fa-solid fa-lock" aria-hidden="true"></i> ${esc(tr('keys'))}
                            </button>
                            <button type="button" class="ges-pmt-btn ges-pmt-btn-sm ges-pmt-btn-danger" data-ges-pmt-action="offboard-user"
                                data-username="${esc(username)}" ${offboardDisabled}>
                                <i class="fa-solid fa-user-slash" aria-hidden="true"></i> ${esc(status === 'disabled' ? tr('offboarded') : tr('offboardBtn'))}
                            </button>
                        </div>
                    </td>
                </tr>
            `;
        }).join('');

    return `
        <div class="ges-pmt-panel">
            <form id="ges-pmt-directory-filter-form" class="ges-pmt-toolbar">
                <div class="ges-pmt-field">
                    <label for="ges-pmt-filter-project">${esc(tr('filterProject'))}</label>
                    <input id="ges-pmt-filter-project" class="ges-pmt-input" type="text"
                        data-ges-pmt-filter="projectId" value="${esc(state.filters.projectId)}"
                        placeholder="${esc(tr('project'))}" autocomplete="off" />
                </div>
                <div class="ges-pmt-field">
                    <label for="ges-pmt-filter-status">${esc(tr('filterStatus'))}</label>
                    <select id="ges-pmt-filter-status" class="ges-pmt-select" data-ges-pmt-filter="status">
                        <option value="" ${state.filters.status === '' ? 'selected' : ''}>${esc(tr('all'))}</option>
                        <option value="active" ${state.filters.status === 'active' ? 'selected' : ''}>${esc(tr('statusActive'))}</option>
                        <option value="suspended" ${state.filters.status === 'suspended' ? 'selected' : ''}>${esc(tr('statusSuspended'))}</option>
                        <option value="disabled" ${state.filters.status === 'disabled' ? 'selected' : ''}>${esc(tr('statusDisabled'))}</option>
                    </select>
                </div>
                <div class="ges-pmt-field">
                    <label for="ges-pmt-filter-preset">${esc(tr('filterPreset'))}</label>
                    <select id="ges-pmt-filter-preset" class="ges-pmt-select" data-ges-pmt-filter="preset">
                        <option value="" ${state.filters.preset === '' ? 'selected' : ''}>${esc(tr('all'))}</option>
                        ${presetOptions.map(name => `
                            <option value="${esc(name)}" ${state.filters.preset === name ? 'selected' : ''}>${esc(presetDisplay(name))}</option>
                        `).join('')}
                    </select>
                </div>
                <button type="submit" class="ges-pmt-btn ges-pmt-btn-sm">
                    <i class="fa-solid fa-filter" aria-hidden="true"></i> ${esc(tr('refresh'))}
                </button>
                <button type="button" class="ges-pmt-btn ges-pmt-btn-primary ges-pmt-btn-sm" data-ges-pmt-action="open-create">
                    <i class="fa-solid fa-user-plus" aria-hidden="true"></i> ${esc(tr('createUser'))}
                </button>
            </form>
            ${errorHtml(state.errors.users)}
            ${state.loading.users && state.users.length === 0 ? loadingHtml() : `
                <div class="ges-pmt-table-wrap">
                    <table class="ges-pmt-table">
                        <thead>
                            <tr>
                                <th>${esc(tr('colUsername'))}</th>
                                <th>${esc(tr('colNameEmail'))}</th>
                                <th>${esc(tr('colPreset'))}</th>
                                <th>${esc(tr('colStatus'))}</th>
                                <th>${esc(tr('colProjects'))}</th>
                                <th>${esc(tr('colQuota'))}</th>
                                <th>${esc(tr('colActions'))}</th>
                            </tr>
                        </thead>
                        <tbody>${rowsHtml}</tbody>
                    </table>
                </div>
            `}
        </div>
    `;
}

function renderUsagePanelHtml() {
    if (state.loading.usage) return loadingHtml();
    if (state.errors.usage) return errorHtml(state.errors.usage);
    const usage = state.usage;
    if (!usage) return `<div class="ges-pmt-placeholder">${esc(tr('noUsage'))}</div>`;
    const totals = usage.totals || {};
    const kpis = [
        { label: tr('totalTokens'), value: formatNumber(totals.total_tokens) },
        { label: tr('requests'), value: formatNumber(totals.request_count) },
        { label: tr('blockedDlp'), value: formatNumber(totals.blocked_count) },
        { label: tr('errors'), value: formatNumber(totals.error_count) },
        { label: tr('promptTokens'), value: formatNumber(totals.prompt_tokens) },
        { label: tr('completionTokens'), value: formatNumber(totals.completion_tokens) }
    ];
    const byUser = Array.isArray(usage.by_user) ? usage.by_user : [];
    const byModel = Array.isArray(usage.top_models)
        ? usage.top_models
        : (Array.isArray(usage.by_model) ? usage.by_model : []);

    const memberRows = byUser.length === 0
        ? `<tr><td colspan="6"><div class="ges-pmt-placeholder">${esc(tr('noUsage'))}</div></td></tr>`
        : byUser.map(row => `
            <tr>
                <td class="ges-pmt-mono">${esc(row.username || tr('notSet'))}</td>
                <td>${esc(formatNumber(row.request_count))}</td>
                <td>${esc(formatNumber(row.blocked_count))}</td>
                <td>${esc(formatNumber(row.error_count))}</td>
                <td>${esc(formatNumber(row.prompt_tokens))}</td>
                <td>${esc(formatNumber(row.completion_tokens))}</td>
                <td><strong>${esc(formatNumber(row.total_tokens))}</strong></td>
            </tr>
        `).join('');

    const modelRows = byModel.length === 0
        ? `<tr><td colspan="5"><div class="ges-pmt-placeholder">${esc(tr('noUsage'))}</div></td></tr>`
        : byModel.map(row => {
            const alias = row.model_alias || row.model || tr('notSet');
            return `
                <tr>
                    <td class="ges-pmt-mono">${esc(alias)}</td>
                    <td>${esc(formatNumber(row.request_count))}</td>
                    <td>${esc(formatNumber(row.blocked_count))}</td>
                    <td>${esc(formatNumber(row.error_count))}</td>
                    <td><strong>${esc(formatNumber(row.total_tokens))}</strong></td>
                </tr>
            `;
        }).join('');

    return `
        <div class="ges-pmt-panel">
            <div>
                <h3 class="ges-pmt-section-title">${esc(tr('usageSummary'))} — <code>${esc(usage.project_id || state.usageProjectId)}</code></h3>
                <div class="ges-pmt-hint">${esc(String(usage.days ?? state.usageDays))} ${esc(tr('days'))} · ${esc(tr('colTime'))}: ${esc(formatTs(usage.start_date))}</div>
            </div>
            <div class="ges-pmt-kpi-strip">
                ${kpis.map(k => `
                    <div class="ges-pmt-kpi">
                        <span class="ges-pmt-kpi-label">${esc(k.label)}</span>
                        <span class="ges-pmt-kpi-value">${esc(k.value)}</span>
                    </div>
                `).join('')}
            </div>
            <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:0.85rem;">
                <div class="ges-pmt-card">
                    <h4 class="ges-pmt-section-title">${esc(tr('byMember'))}</h4>
                    <div class="ges-pmt-table-wrap">
                        <table class="ges-pmt-table">
                            <thead>
                                <tr>
                                    <th>${esc(tr('colUsername'))}</th>
                                    <th>${esc(tr('requests'))}</th>
                                    <th>${esc(tr('blockedDlp'))}</th>
                                    <th>${esc(tr('errors'))}</th>
                                    <th>${esc(tr('promptTokens'))}</th>
                                    <th>${esc(tr('completionTokens'))}</th>
                                    <th>${esc(tr('totalTokens'))}</th>
                                </tr>
                            </thead>
                            <tbody>${memberRows}</tbody>
                        </table>
                    </div>
                </div>
                <div class="ges-pmt-card">
                    <h4 class="ges-pmt-section-title">${esc(tr('byModel'))}</h4>
                    <div class="ges-pmt-table-wrap">
                        <table class="ges-pmt-table">
                            <thead>
                                <tr>
                                    <th>${esc(tr('colTarget'))}</th>
                                    <th>${esc(tr('requests'))}</th>
                                    <th>${esc(tr('blockedDlp'))}</th>
                                    <th>${esc(tr('errors'))}</th>
                                    <th>${esc(tr('totalTokens'))}</th>
                                </tr>
                            </thead>
                            <tbody>${modelRows}</tbody>
                        </table>
                    </div>
                </div>
            </div>
        </div>
    `;
}

function renderAuditPanelHtml() {
    if (state.loading.audit) return loadingHtml();
    if (state.errors.audit) return errorHtml(state.errors.audit);
    const audit = state.audit;
    if (!audit) return `<div class="ges-pmt-placeholder">${esc(tr('noAudit'))}</div>`;
    const combined = combineGatewayAuthLogs(audit);
    const rowsHtml = combined.length === 0
        ? `<tr><td colspan="8"><div class="ges-pmt-placeholder">${esc(tr('noAudit'))}</div></td></tr>`
        : combined.map(row => {
            const isGateway = row._source === 'gateway';
            const sourceLabel = isGateway ? tr('sourceGateway') : tr('sourceAuth');
            const sourceCls = isGateway ? 'ges-pmt-pill-info' : 'ges-pmt-pill-warn';
            const actor = row.actor_username || tr('notSet');
            const eventText = isGateway
                ? `${row.endpoint || tr('notSet')}`
                : `${row.event_type || tr('notSet')}`;
            const targetText = isGateway
                ? (row.model_alias || row.upstream_id || tr('notSet'))
                : (row.target_username || tr('notSet'));
            const statusText = isGateway
                ? `${row.status || tr('notSet')}${row.http_status !== null && row.http_status !== undefined ? ` (${row.http_status})` : ''}`
                : `${row.status || tr('notSet')}`;
            const tokensText = isGateway ? formatNumber(row.total_tokens) : tr('notSet');
            let detailsText = '';
            if (isGateway) {
                const bits = [];
                if (row.dlp_findings_count) bits.push(`DLP: ${row.dlp_findings_count}`);
                if (row.client_ip) bits.push(`IP: ${row.client_ip}`);
                if (row.error_message) bits.push(String(row.error_message));
                detailsText = bits.join(' · ');
            } else {
                const bits = [];
                if (row.ip_address) bits.push(`IP: ${row.ip_address}`);
                if (row.details) {
                    const raw = typeof row.details === 'string' ? row.details : JSON.stringify(row.details);
                    bits.push(raw.length > 160 ? `${raw.slice(0, 160)}…` : raw);
                }
                detailsText = bits.join(' · ');
            }
            return `
                <tr>
                    <td class="ges-pmt-mono" style="white-space:nowrap;">${esc(formatTs(row.created_at))}</td>
                    <td><span class="ges-pmt-pill ${sourceCls}">${esc(sourceLabel)}</span></td>
                    <td class="ges-pmt-mono">${esc(actor)}</td>
                    <td class="ges-pmt-mono">${esc(eventText)}</td>
                    <td class="ges-pmt-mono">${esc(targetText)}</td>
                    <td>${esc(statusText)}</td>
                    <td>${esc(tokensText)}</td>
                    <td class="ges-pmt-hint" style="max-width:280px;word-break:break-word;">${esc(detailsText || tr('notSet'))}</td>
                </tr>
            `;
        }).join('');

    return `
        <div class="ges-pmt-panel">
            <div class="ges-pmt-card">
                <h4 class="ges-pmt-section-title">
                    <i class="fa-solid fa-clipboard-list" aria-hidden="true" style="color:var(--brand);"></i>
                    ${esc(tr('auditEvents'))}
                </h4>
                <div class="ges-pmt-table-wrap">
                    <table class="ges-pmt-table">
                        <thead>
                            <tr>
                                <th>${esc(tr('colTime'))}</th>
                                <th>${esc(tr('colSource'))}</th>
                                <th>${esc(tr('colActor'))}</th>
                                <th>${esc(tr('colEvent'))}</th>
                                <th>${esc(tr('colTarget'))}</th>
                                <th>${esc(tr('colStatusCol'))}</th>
                                <th>${esc(tr('colTokens'))}</th>
                                <th>${esc(tr('colDetails'))}</th>
                            </tr>
                        </thead>
                        <tbody>${rowsHtml}</tbody>
                    </table>
                </div>
            </div>
        </div>
    `;
}

function renderUsageAuditPanelHtml() {
    const hasProject = Boolean(String(state.usageProjectId || '').trim());
    return `
        <div class="ges-pmt-panel">
            <form id="ges-pmt-usage-audit-form" class="ges-pmt-toolbar">
                <div class="ges-pmt-field">
                    <label for="ges-pmt-usage-project">${esc(tr('usageProject'))}</label>
                    <input id="ges-pmt-usage-project" class="ges-pmt-input" type="text"
                        value="${esc(state.usageProjectId)}" placeholder="${esc(tr('project'))}" autocomplete="off" />
                </div>
                <div class="ges-pmt-field" style="min-width:110px;">
                    <label for="ges-pmt-usage-days">${esc(tr('days'))}</label>
                    <input id="ges-pmt-usage-days" class="ges-pmt-input" type="number" min="1" max="365"
                        value="${esc(state.usageDays)}" />
                </div>
                <div class="ges-pmt-field" style="min-width:120px;">
                    <label for="ges-pmt-audit-limit">${esc(tr('auditLimit'))}</label>
                    <input id="ges-pmt-audit-limit" class="ges-pmt-input" type="number" min="1" max="500"
                        value="${esc(state.auditLimit)}" />
                </div>
                <button type="submit" class="ges-pmt-btn ges-pmt-btn-primary ges-pmt-btn-sm">
                    <i class="fa-solid fa-play" aria-hidden="true"></i> ${esc(tr('apply'))}
                </button>
                <button type="button" class="ges-pmt-btn ges-pmt-btn-sm" data-ges-pmt-action="refresh-usage-audit">
                    <i class="fa-solid fa-arrows-rotate" aria-hidden="true"></i> ${esc(tr('refresh'))}
                </button>
            </form>
            ${hasProject ? `
                ${renderUsagePanelHtml()}
                ${renderAuditPanelHtml()}
            ` : `<div class="ges-pmt-alert-info">${esc(tr('selectProjectFirst'))}</div>`}
        </div>
    `;
}

function renderLivePanelHtml() {
    const live = state.live || {};
    const snap = live.data || emptyLiveSnapshot();
    const summary = snap.summary || emptyLiveSnapshot().summary;
    const projectId = live.projectId || resolveLiveProjectId();
    const refreshMs = Number(live.refreshMs) || 0;
    const refreshOptions = [
        [0, tr('liveOff')],
        [2000, '2s'],
        [5000, '5s']
    ];
    const kpis = [
        { label: tr('liveActiveCalls'), value: summary.total_active },
        { label: tr('liveQueuedCalls'), value: summary.total_queued },
        { label: tr('liveActiveUsers'), value: summary.active_users },
        { label: tr('liveSpamBlocked'), value: summary.total_spam_rejected }
    ];
    const perUserRows = snap.per_user.length
        ? snap.per_user.map((user) => {
            const clientTypes = user.client_types.length
                ? user.client_types.map(ct => `<span class="ges-pmt-chip">${esc(ct)}</span>`).join(' ')
                : tr('notSet');
            return `
                <tr>
                    <td class="ges-pmt-mono">${esc(user.username || tr('notSet'))}</td>
                    <td>${esc(user.role || tr('notSet'))}</td>
                    <td class="ges-pmt-mono">${esc(user.project_ids.length ? user.project_ids.join(', ') : tr('notSet'))}</td>
                    <td><strong>${esc(String(user.active_count))}</strong> / ${esc(liveLimitText(user.max_concurrent_limit))}</td>
                    <td><strong>${esc(String(user.queued_count))}</strong> / ${esc(liveLimitText(user.max_queued_limit))}</td>
                    <td>${esc(String(user.total_in_flight))}</td>
                    <td class="ges-pmt-mono">${esc(formatLiveMs(user.min_interval_ms))}</td>
                    <td>${liveSpamPillHtml(user.spam_rejected_count)}</td>
                    <td>${clientTypes}</td>
                </tr>
            `;
        }).join('')
        : `<tr><td colspan="9"><div class="ges-pmt-placeholder">${esc(tr('liveNoUsers'))}</div></td></tr>`;

    const callRows = snap.sessions.length
        ? snap.sessions.map((session) => {
            const requestId = String(session.request_id || '');
            const busy = live.cancellingId === requestId;
            const clientBits = [session.client_type, session.device_id, session.client_ip].filter(Boolean);
            const clientHtml = clientBits.length
                ? `<div>${esc(clientBits[0])}</div>${clientBits.slice(1).map(bit => `<div class="ges-pmt-hint">${esc(bit)}</div>`).join('')}`
                : `<span class="ges-pmt-hint">${esc(tr('notSet'))}</span>`;
            const modelBits = [session.model_alias, session.key_alias, session.upstream_id].filter(Boolean);
            const modelHtml = modelBits.length
                ? `<div>${esc(modelBits[0])}</div>${modelBits.slice(1).map(bit => `<div class="ges-pmt-hint">${esc(bit)}</div>`).join('')}`
                : `<span class="ges-pmt-hint">${esc(tr('notSet'))}</span>`;
            return `
                <tr>
                    <td class="ges-pmt-mono">${esc(requestId || tr('notSet'))}</td>
                    <td>
                        <div>${esc(session.username || tr('notSet'))}</div>
                        ${session.role ? `<div class="ges-pmt-hint">${esc(session.role)}</div>` : ''}
                    </td>
                    <td>${esc(session.project_id || tr('notSet'))}</td>
                    <td>${modelHtml}</td>
                    <td>${clientHtml}</td>
                    <td>${liveStateBadgeHtml(session.state)}</td>
                    <td>
                        <div>${esc(tr('liveElapsed'))}: <strong>${esc(formatLiveMs(session.elapsed_ms))}</strong></div>
                        <div class="ges-pmt-hint">${esc(tr('liveWait'))}: ${esc(formatLiveMs(session.queue_wait_ms))}</div>
                    </td>
                    <td>${esc(session.stream ? tr('yes') : tr('no'))}</td>
                    <td>
                        <button type="button" class="ges-pmt-btn ges-pmt-btn-sm ges-pmt-btn-danger"
                            data-ges-pmt-action="cancel-live-call" data-request-id="${esc(requestId)}"
                            ${busy ? 'disabled' : ''}>
                            <i class="fa-solid fa-xmark" aria-hidden="true"></i> ${esc(tr('cancel'))}
                        </button>
                    </td>
                </tr>
            `;
        }).join('')
        : `<tr><td colspan="9"><div class="ges-pmt-placeholder">${esc(tr('liveNoCalls'))}</div></td></tr>`;

    const contentHtml = live.loading && !live.data
        ? loadingHtml()
        : `
            <div class="ges-pmt-kpi-strip">
                ${kpis.map(kpi => `
                    <div class="ges-pmt-kpi">
                        <span class="ges-pmt-kpi-label">${esc(kpi.label)}</span>
                        <span class="ges-pmt-kpi-value">${esc(String(kpi.value))}</span>
                    </div>
                `).join('')}
            </div>
            <div class="ges-pmt-card">
                <h4 class="ges-pmt-section-title">${esc(tr('livePerUserHeading'))}</h4>
                <div class="ges-pmt-table-wrap">
                    <table class="ges-pmt-table">
                        <thead>
                            <tr>
                                <th>${esc(tr('colUsername'))}</th>
                                <th>${esc(tr('liveRole'))}</th>
                                <th>${esc(tr('colProjects'))}</th>
                                <th>${esc(tr('liveActiveLimit'))}</th>
                                <th>${esc(tr('liveQueuedLimit'))}</th>
                                <th>${esc(tr('liveInFlight'))}</th>
                                <th>${esc(tr('liveMinInterval'))}</th>
                                <th>${esc(tr('liveSpam'))}</th>
                                <th>${esc(tr('liveClientTypes'))}</th>
                            </tr>
                        </thead>
                        <tbody>${perUserRows}</tbody>
                    </table>
                </div>
            </div>
            <div class="ges-pmt-card">
                <h4 class="ges-pmt-section-title">${esc(tr('liveCallsHeading'))}</h4>
                <div class="ges-pmt-table-wrap">
                    <table class="ges-pmt-table">
                        <thead>
                            <tr>
                                <th>${esc(tr('liveColRequestId'))}</th>
                                <th>${esc(tr('colUsername'))}</th>
                                <th>${esc(tr('project'))}</th>
                                <th>${esc(tr('liveColModel'))}</th>
                                <th>${esc(tr('liveColClientDevice'))}</th>
                                <th>${esc(tr('liveColState'))}</th>
                                <th>${esc(tr('liveColElapsedWait'))}</th>
                                <th>${esc(tr('liveColStream'))}</th>
                                <th>${esc(tr('colActions'))}</th>
                            </tr>
                        </thead>
                        <tbody>${callRows}</tbody>
                    </table>
                </div>
            </div>
        `;

    return `
        <div class="ges-pmt-panel">
            <form id="ges-pmt-live-form" class="ges-pmt-toolbar">
                <div class="ges-pmt-field">
                    <label for="ges-pmt-live-project">${esc(tr('project'))}</label>
                    <input id="ges-pmt-live-project" class="ges-pmt-input" type="text"
                        value="${esc(projectId)}" placeholder="${esc(tr('project'))}" autocomplete="off" />
                </div>
                <div class="ges-pmt-field" style="min-width:140px;">
                    <label for="ges-pmt-live-refresh">${esc(tr('liveAutoRefresh'))}</label>
                    <select id="ges-pmt-live-refresh" class="ges-pmt-select" data-ges-pmt-live-refresh>
                        ${refreshOptions.map(([value, label]) => `<option value="${esc(String(value))}"${refreshMs === value ? ' selected' : ''}>${esc(label)}</option>`).join('')}
                    </select>
                </div>
                <button type="submit" class="ges-pmt-btn ges-pmt-btn-primary ges-pmt-btn-sm" ${live.loading ? 'disabled' : ''}>
                    <i class="fa-solid ${live.loading ? 'fa-spinner fa-spin' : 'fa-arrows-rotate'}" aria-hidden="true"></i> ${esc(tr('refresh'))}
                </button>
            </form>
            <div>
                <h3 class="ges-pmt-section-title">${esc(tr('liveHeading'))}</h3>
                <div class="ges-pmt-hint">
                    ${esc(tr('liveHint'))}${live.loadedAt ? ` · ${esc(tr('liveUpdated'))}: ${esc(live.loadedAt)}` : ''}
                </div>
            </div>
            ${errorHtml(live.error)}
            ${contentHtml}
        </div>
    `;
}

function renderMain() {
    if (!hostContainer) return;
    if (state.membershipRestrictedRole) {
        injectStyles();
        hostContainer.innerHTML = renderMembershipRestrictedHtml();
        return;
    }
    if (state.forbidden) {
        injectStyles();
        hostContainer.innerHTML = renderForbiddenHtml();
        return;
    }
    injectStyles();

    const leadOnly = isLeadOnlyActor(state.projectId);
    let bodyHtml = '';
    if (leadOnly && state.activeTab !== 'memberships') {
        state.activeTab = 'memberships';
    }
    if (state.activeTab === 'presets') bodyHtml = renderPresetsPanelHtml();
    else if (state.activeTab === 'directory') bodyHtml = renderDirectoryPanelHtml();
    else if (state.activeTab === 'memberships') bodyHtml = renderMembershipsPanelHtml();
    else if (state.activeTab === 'live') bodyHtml = renderLivePanelHtml();
    else bodyHtml = renderUsageAuditPanelHtml();

    const projectLabel = state.projectId && state.projectId !== 'default'
        ? state.projectId
        : (defaultProjectValue() || tr('project'));

    hostContainer.innerHTML = `
        <div class="ges-pmt-shell">
            <div class="view-header ges-pmt-header-bar">
                <div>
                    <h2><i class="fa-solid fa-users-gear" aria-hidden="true" style="color:var(--brand);"></i> ${esc(tr('title'))}</h2>
                    <p class="description-text">${esc(tr('subtitle'))}</p>
                </div>
                <div class="ges-pmt-header-actions">
                    ${isAdminAccount() ? `
                    <a href="/app/admin/audit?tab=policy" data-route="/app/admin/audit?tab=policy" class="ges-pmt-btn ges-pmt-btn-sm">
                        <i class="fa-solid fa-shield-halved" aria-hidden="true"></i>
                        ${esc(tr('globalAuthPolicyLink'))}
                    </a>` : ''}
                    <span class="ges-pmt-pill">${esc(tr('project'))}: <code>${esc(projectLabel)}</code></span>
                </div>
            </div>

            <div class="ges-pmt-subtabs" role="tablist" aria-label="${esc(tr('title'))}">
                ${!leadOnly ? `
                <button type="button" class="ges-pmt-subtab-btn ${state.activeTab === 'presets' ? 'is-active' : ''}"
                    data-ges-pmt-action="switch-tab" data-tab="presets" role="tab">
                    <i class="fa-solid fa-id-card-clip" aria-hidden="true"></i>
                    ${esc(tr('tabPresets'))}
                    <span class="ges-pmt-count-badge">${esc(state.presets.length)}</span>
                </button>
                <button type="button" class="ges-pmt-subtab-btn ${state.activeTab === 'directory' ? 'is-active' : ''}"
                    data-ges-pmt-action="switch-tab" data-tab="directory" role="tab">
                    <i class="fa-solid fa-people-group" aria-hidden="true"></i>
                    ${esc(tr('tabDirectory'))}
                    <span class="ges-pmt-count-badge">${esc(state.users.length)}</span>
                </button>` : ''}
                <button type="button" class="ges-pmt-subtab-btn ${state.activeTab === 'memberships' ? 'is-active' : ''}"
                    data-ges-pmt-action="switch-tab" data-tab="memberships" role="tab">
                    <i class="fa-solid fa-share-nodes" aria-hidden="true"></i>
                    ${esc(tr('tabMemberships'))}
                    <span class="ges-pmt-count-badge">${esc(state.memberships.items.length)}</span>
                </button>
                ${!leadOnly ? `
                <button type="button" class="ges-pmt-subtab-btn ${state.activeTab === 'usage-audit' ? 'is-active' : ''}"
                    data-ges-pmt-action="switch-tab" data-tab="usage-audit" role="tab">
                    <i class="fa-solid fa-chart-line" aria-hidden="true"></i>
                    ${esc(tr('tabUsageAudit'))}
                </button>
                <button type="button" class="ges-pmt-subtab-btn ${state.activeTab === 'live' ? 'is-active' : ''}"
                    data-ges-pmt-action="switch-tab" data-tab="live" role="tab">
                    <i class="fa-solid fa-tower-broadcast" aria-hidden="true"></i>
                    ${esc(tr('tabLive'))}
                    <span class="ges-pmt-count-badge">${esc(String(Number(state.live?.data?.summary?.total_active) || 0))}</span>
                </button>` : ''}
            </div>

            ${bodyHtml}
        </div>
    `;
}

// =========================================================================
// Action Modal
// =========================================================================

function getModalDialog() {
    let dlg = document.getElementById(MODAL_ID);
    if (!dlg) {
        dlg = document.createElement('dialog');
        dlg.id = MODAL_ID;
        dlg.className = 'ges-pmt-dialog';
        document.body.appendChild(dlg);
        bindModalDialog(dlg);
    }
    return dlg;
}

function bindModalDialog(dlg) {
    if (dlg.dataset.gesPmtBound === 'true') return;
    dlg.dataset.gesPmtBound = 'true';

    dlg.addEventListener('click', async (e) => {
        const btn = e.target?.closest?.('[data-ges-pmt-modal-action]');
        if (!btn) return;
        const action = btn.getAttribute('data-ges-pmt-modal-action');
        if (action === 'close') {
            closeModal();
        } else if (action === 'copy-secret') {
            await copySecret(state.modal?.secret);
        } else if (action === 'copy-creds') {
            await copySecret(state.modal?.kit?.credsText || state.modal?.secret);
        } else if (action === 'copy-codevista') {
            await copySecret(state.modal?.kit?.codevistaJsonStr);
        } else if (action === 'copy-cli') {
            await copySecret(state.modal?.kit?.cliCommandsStr);
        } else if (action === 'copy-all-kit') {
            await copySecret(state.modal?.kit?.handoverAllStr || state.modal?.secret);
        } else if (action === 'generate-password') {
            const pw = generateTempPassword();
            const pwEl = dlg.querySelector('#ges-pmt-create-password');
            if (pwEl) {
                pwEl.value = pw;
                pwEl.type = 'text';
            }
            const toggleBtn = dlg.querySelector('[data-ges-pmt-modal-action="toggle-password"]');
            if (toggleBtn) toggleBtn.textContent = tr('hidePassword');
        } else if (action === 'toggle-password') {
            const pwEl = dlg.querySelector('#ges-pmt-create-password');
            if (pwEl) {
                const show = pwEl.type === 'password';
                pwEl.type = show ? 'text' : 'password';
                btn.textContent = show ? tr('hidePassword') : tr('showPassword');
            }
        } else if (action === 'create-mcp-quick') {
            if (!state.modal || state.modal.type !== 'create') return;
            const mode = btn.getAttribute('data-mcp-mode') || 'all';
            const visible = pmVisibleMcpCatalog();
            if (mode === 'all') {
                state.modal.mcpMode = 'all';
                state.modal.mcpSelected = new Set(visible.map(i => i.id));
            } else if (mode === 'read') {
                const readIds = visible.filter(i => pmNormalizeMcpAccess(i.access) === 'read').map(i => i.id);
                state.modal.mcpMode = readIds.length ? 'custom' : 'none';
                state.modal.mcpSelected = new Set(readIds);
            } else {
                state.modal.mcpMode = 'none';
                state.modal.mcpSelected = new Set();
            }
            state.modal.mcpDirty = true;
            syncCreateMcpDom(dlg, state.modal);
        } else if (action === 'perm-mcp-quick') {
            if (!state.modal || state.modal.type !== 'permissions') return;
            const mode = btn.getAttribute('data-mcp-mode') || 'all';
            const visible = pmVisibleMcpCatalog();
            if (mode === 'all') {
                state.modal.mcpMode = 'all';
                state.modal.mcpSelected = new Set(visible.map(i => i.id));
            } else if (mode === 'read') {
                const readIds = visible.filter(i => pmNormalizeMcpAccess(i.access) === 'read').map(i => i.id);
                state.modal.mcpMode = readIds.length ? 'custom' : 'none';
                state.modal.mcpSelected = new Set(readIds);
            } else {
                state.modal.mcpMode = 'none';
                state.modal.mcpSelected = new Set();
            }
            dlg.querySelectorAll('[data-ges-pmt-mcp-checkbox]').forEach((cb) => {
                const id = String(cb.getAttribute('data-tool-id') || '');
                cb.checked = state.modal.mcpMode === 'all' || (state.modal.mcpMode === 'custom' && state.modal.mcpSelected.has(id));
            });
            updatePmMcpItemDom('');
        } else if (action === 'reset-permissions') {
            await submitResetPermissions();
        } else if (action === 'reset-mcp') {
            await submitResetMcpPermissions();
        } else if (action === 'create-reset-caps' || action === 'edit-reset-caps') {
            const prefix = action === 'create-reset-caps' ? 'create' : 'edit';
            if (!state.modal || state.modal.type !== prefix) return;
            const defaults = Array.isArray(state.modal.capsDefault) ? state.modal.capsDefault : [];
            state.modal.capsSelected = new Set(defaults);
            state.modal.capsDirty = false;
            state.modal.capsReset = prefix === 'edit';
            syncInlineCapsDom(dlg, prefix, state.modal);
        }
    });

    dlg.addEventListener('change', (e) => {
        if (state.modal && (state.modal.type === 'role-create' || state.modal.type === 'role-edit')) {
            const roleCapCb = e.target?.closest?.('[data-ges-pmt-role-cap-checkbox]');
            if (roleCapCb) {
                const capId = String(roleCapCb.getAttribute('data-cap-id') || '').trim();
                if (!capId) return;
                const sel = state.modal.capabilities instanceof Set
                    ? state.modal.capabilities
                    : new Set(state.modal.capabilities || []);
                if (roleCapCb.checked) sel.add(capId);
                else sel.delete(capId);
                state.modal.capabilities = sel;
                const countEl = dlg.querySelector('[data-ges-pmt-role-caps-count]');
                if (countEl) countEl.textContent = String(sel.size);
            }
            return;
        }
        if (state.modal && (state.modal.type === 'create' || state.modal.type === 'edit')) {
            const inlineCapCb = e.target?.closest?.('[data-ges-pmt-inline-cap-checkbox]');
            if (inlineCapCb) {
                const prefix = String(inlineCapCb.getAttribute('data-prefix') || '');
                const capId = String(inlineCapCb.getAttribute('data-cap-id') || '').trim();
                if (!capId || prefix !== state.modal.type) return;
                if (inlineCapCb.disabled || isCapLockedForActor((state.permissionCatalog || []).find(c => c.id === capId) || capId).locked) {
                    inlineCapCb.checked = state.modal.capsSelected instanceof Set && state.modal.capsSelected.has(capId);
                    return;
                }
                const sel = state.modal.capsSelected instanceof Set
                    ? state.modal.capsSelected
                    : new Set(state.modal.capsSelected || []);
                if (inlineCapCb.checked) sel.add(capId);
                else sel.delete(capId);
                state.modal.capsSelected = sel;
                state.modal.capsDirty = true;
                state.modal.capsReset = false;
                syncInlineCapsDom(dlg, prefix, state.modal);
                return;
            }
            if (state.modal.type === 'edit' && e.target?.id === 'ges-pmt-edit-preset') {
                const nextPreset = String(e.target.value || '').trim().toLowerCase();
                state.modal.preset = nextPreset;
                const defaults = pmRolePresetCapabilities(nextPreset);
                state.modal.capsDefault = defaults;
                state.modal.capsSelected = new Set(defaults);
                state.modal.capsDirty = false;
                state.modal.capsReset = false;
                updateRolePresetPreviewDom(dlg, 'edit', nextPreset);
                syncInlineCapsDom(dlg, 'edit', state.modal);
                return;
            }
        }
        if (state.modal && state.modal.type === 'create') {
            if (e.target?.id === 'ges-pmt-create-preset') {
                const nextPreset = String(e.target.value || '').trim().toLowerCase();
                state.modal.preset = nextPreset;
                const defaults = pmRolePresetCapabilities(nextPreset);
                state.modal.capsDefault = defaults;
                state.modal.capsSelected = new Set(defaults);
                state.modal.capsDirty = false;
                state.modal.capsReset = false;
                updateCreatePresetPreviewDom(dlg, nextPreset);
                syncInlineCapsDom(dlg, 'create', state.modal);
                if (!state.modal.mcpDirty) {
                    const scope = resolvePresetMcpScope(nextPreset);
                    state.modal.mcpMode = scope.mode;
                    state.modal.mcpSelected = new Set(
                        scope.mode === 'all' ? pmVisibleMcpCatalog().map(i => i.id) : scope.selected
                    );
                    syncCreateMcpDom(dlg, state.modal);
                }
                return;
            }
            const createMcpCb = e.target?.closest?.('[data-ges-pmt-create-mcp-checkbox]');
            if (createMcpCb) {
                const toolId = String(createMcpCb.getAttribute('data-tool-id') || '').trim();
                if (!toolId) return;
                const baseSet = state.modal.mcpMode === 'all'
                    ? new Set(pmVisibleMcpCatalog().map(i => i.id))
                    : new Set(state.modal.mcpSelected || []);
                if (createMcpCb.checked) baseSet.add(toolId);
                else baseSet.delete(toolId);
                const filtered = Array.from(baseSet).filter(id => id !== '*' && id !== '__none__');
                state.modal.mcpSelected = new Set(filtered);
                state.modal.mcpMode = filtered.length ? 'custom' : 'none';
                state.modal.mcpDirty = true;
                syncCreateMcpDom(dlg, state.modal);
                return;
            }
        }
        if (!state.modal || state.modal.type !== 'permissions') return;
        const mcpCb = e.target?.closest?.('[data-ges-pmt-mcp-checkbox]');
        if (mcpCb) {
            const toolId = String(mcpCb.getAttribute('data-tool-id') || '').trim();
            if (!toolId) return;
            const allIds = pmMcpAllIds([
                state.modal.mcpDefaultSelected || [],
                Array.from(state.modal.mcpSelected || []),
                state.modal.mcpEffective || []
            ]);
            const baseSet = state.modal.mcpMode === 'all'
                ? new Set(allIds)
                : new Set(state.modal.mcpSelected || []);
            if (mcpCb.checked) baseSet.add(toolId);
            else baseSet.delete(toolId);
            const filtered = Array.from(baseSet).filter(id => id !== '*' && id !== '__none__');
            state.modal.mcpSelected = new Set(filtered);
            state.modal.mcpMode = filtered.length ? 'custom' : 'none';
            updatePmMcpItemDom(toolId);
            return;
        }
        const cb = e.target?.closest?.('[data-ges-pmt-perm-checkbox]');
        if (!cb) return;
        const capId = String(cb.getAttribute('data-cap-id') || '').trim();
        if (!capId) return;
        if (cb.disabled || isCapLockedForActor((state.permissionCatalog || []).find(c => c.id === capId) || capId).locked) {
            cb.checked = state.modal.selected instanceof Set && state.modal.selected.has(capId);
            return;
        }
        const selected = state.modal.selected instanceof Set
            ? state.modal.selected
            : new Set(state.modal.selected || []);
        if (cb.checked) selected.add(capId);
        else selected.delete(capId);
        state.modal.selected = selected;
        updatePmPermItemDom(capId);
    });

    dlg.addEventListener('submit', async (e) => {
        if (!e.target?.matches?.('[data-ges-pmt-modal-form]')) return;
        e.preventDefault();
        await handleModalSubmit();
    });

    dlg.addEventListener('close', () => {
        if (!state.modal) return;
        state.modal = null;
        dlg.innerHTML = '';
    });
}

function renderModal() {
    const dlg = getModalDialog();
    const m = state.modal;
    if (!m) {
        dlg.innerHTML = '';
        if (dlg.open) dlg.close();
        return;
    }
    const wideTypes = new Set(['secret', 'permissions', 'create', 'edit', 'role-create', 'role-edit']);
    dlg.classList.toggle('ges-pmt-dialog-wide', wideTypes.has(m.type));
    dlg.innerHTML = renderModalInnerHtml(m);
    if (!dlg.open) {
        dlg.showModal();
    }
}

function closeModal() {
    const dlg = typeof document !== 'undefined' ? document.getElementById(MODAL_ID) : null;
    state.modal = null;
    if (dlg) {
        if (dlg.open) dlg.close();
        dlg.innerHTML = '';
    }
}

function setModalError(message) {
    const dlg = typeof document !== 'undefined' ? document.getElementById(MODAL_ID) : null;
    const el = dlg ? dlg.querySelector('[data-ges-pmt-modal-error]') : null;
    if (el) {
        el.innerHTML = message ? `<div class="ges-pmt-alert-err">${esc(message)}</div>` : '';
    } else if (message) {
        PBWorkbench.showToast(message, 'warning');
    }
}

function clearModalError() {
    setModalError('');
}

function resolvePresetMcpScope(presetName) {
    const match = findRoleSpec(presetName);
    if (!match) return { mode: 'none', selected: [] };
    return pmRoleMcpScopeFromRaw(match.effective_mcp_tools ?? match.mcp_tools, match.allowed_tools ?? match.allowed_mcp_tools);
}

function formatPresetMcpText(preset) {
    const scope = pmRoleMcpScopeFromRaw(preset?.effective_mcp_tools ?? preset?.mcp_tools, preset?.allowed_tools ?? preset?.allowed_mcp_tools);
    const count = scope.mode === 'custom'
        ? scope.selected.length
        : (scope.mode === 'all' ? pmVisibleMcpCatalog().length : 0);
    return scope.mode === 'all'
        ? tr('mcpBadgeAll')
        : (scope.mode === 'none' ? tr('mcpBadgeNone') : tr('mcpBadgeCount', { count }));
}

function renderPresetSelectOptions(selected) {
    const current = String(selected || '').trim().toLowerCase();
    const options = [];
    const seen = new Set();
    (state.presets || []).forEach((p) => {
        const name = String(p?.role_preset || '').trim().toLowerCase();
        if (!name || seen.has(name)) return;
        seen.add(name);
        const mcpSuffix = formatPresetMcpText(p);
        options.push({ name, label: `${presetCardLabel(p)} — ${mcpSuffix}` });
    });
    if (options.length === 0) {
        FALLBACK_PRESETS.forEach((name) => {
            if (seen.has(name)) return;
            seen.add(name);
            options.push({ name, label: presetDisplay(name) });
        });
    }
    const legacyOptions = [];
    if (isAdminAccount() && Array.isArray(state.legacyRoles) && state.legacyRoles.length > 0) {
        state.legacyRoles.forEach((p) => {
            const name = String(p?.role_preset || p?.role_id || '').trim().toLowerCase();
            if (!name || seen.has(name)) return;
            seen.add(name);
            legacyOptions.push({ name, label: `${presetCardLabel(p)} (${tr('legacyBadge')})` });
        });
    }
    if (current && !seen.has(current)) {
        options.push({ name: current, label: presetDisplay(current) });
    }
    const mainHtml = options.map(opt => `
        <option value="${esc(opt.name)}" ${opt.name === current ? 'selected' : ''}>${esc(opt.label)}</option>
    `).join('');
    const legacyHtml = legacyOptions.length > 0
        ? `<optgroup label="${esc(tr('legacyRolesLabel'))}">${legacyOptions.map(opt => `
            <option value="${esc(opt.name)}" ${opt.name === current ? 'selected' : ''}>${esc(opt.label)}</option>
        `).join('')}</optgroup>`
        : '';
    return mainHtml + legacyHtml;
}

function generateTempPassword(length = 14) {
    const upper = 'ABCDEFGHJKLMNPQRSTUVWXYZ';
    const lower = 'abcdefghijkmnopqrstuvwxyz';
    const digits = '23456789';
    const symbols = '@#$!_-';
    const all = upper + lower + digits + symbols;
    const pick = (pool, rnd) => pool[rnd % pool.length];
    const buf = new Uint32Array(Math.max(12, length));
    if (typeof crypto !== 'undefined' && typeof crypto.getRandomValues === 'function') {
        crypto.getRandomValues(buf);
    } else {
        for (let i = 0; i < buf.length; i += 1) {
            buf[i] = Math.floor(Math.random() * 0xffffffff);
        }
    }
    const chars = [
        pick(upper, buf[0]),
        pick(lower, buf[1]),
        pick(digits, buf[2]),
        pick(symbols, buf[3])
    ];
    for (let i = 4; i < buf.length; i += 1) {
        chars.push(pick(all, buf[i]));
    }
    return chars.join('');
}

function parseNameOrEmail(raw, separateEmail = '') {
    const text = String(raw || '').trim();
    const extraEmail = String(separateEmail || '').trim();
    const angleMatch = text.match(/^([^<]+)<([^>]+)>$/);
    if (angleMatch) {
        return {
            displayName: angleMatch[1].trim(),
            email: extraEmail || angleMatch[2].trim()
        };
    }
    if (text.includes('@') && !/\s/.test(text)) {
        return {
            displayName: text.split('@')[0] || text,
            email: extraEmail || text
        };
    }
    return {
        displayName: text,
        email: extraEmail
    };
}

function buildCodeVistaHandoverKit({ username, tempPassword, rolePreset, projectId, secret }) {
    const origin = (typeof window !== 'undefined' && window.location && window.location.origin && window.location.origin !== 'null')
        ? String(window.location.origin).replace(/\/+$/, '')
        : 'http://localhost:8080';
    let host = 'localhost';
    try {
        host = new URL(origin).hostname || 'localhost';
    } catch (_) {
        host = 'localhost';
    }
    const cleanProject = String(projectId || defaultProjectValue() || 'default').trim() || 'default';
    const token = String(secret || '').trim();
    const codevistaConfig = {
        gateway: {
            url: `${origin}/v1`,
            brokerUrl: origin,
            requireAuth: true,
            lockProviders: true,
            allowDeviceFlow: true,
            modelRefreshSeconds: 60
        },
        network: {
            allowedHosts: [host]
        },
        mcp: {
            servers: {
                'project-brain': {
                    type: 'remote',
                    url: `${origin}/mcp-http`,
                    headers: {
                        Authorization: `Bearer ${token}`,
                        'X-PB-Project-Id': cleanProject
                    },
                    oauth: false,
                    protocol: 'auto'
                }
            }
        }
    };
    const codevistaJsonStr = JSON.stringify(codevistaConfig, null, 2);
    const cliCommandsStr = [
        `codevista login --gateway-url ${origin}`,
        'codevista mcp list'
    ].join('\n');
    const isVi = activeLocale() === 'vi';
    const credsLines = [
        isVi ? `Tài khoản: ${username}` : `Username: ${username}`,
        tempPassword ? (isVi ? `Mật khẩu tạm: ${tempPassword}` : `Temporary password: ${tempPassword}`) : '',
        isVi ? `Vai trò: ${presetDisplay(rolePreset)} (${rolePreset || 'developer'})` : `Role: ${presetDisplay(rolePreset)} (${rolePreset || 'developer'})`,
        isVi ? `Dự án: ${cleanProject}` : `Project: ${cleanProject}`,
        isVi ? `Token CodeVista (pb_pat_*): ${token}` : `CodeVista Token (pb_pat_*): ${token}`
    ].filter(Boolean);
    const credsText = credsLines.join('\n');
    const handoverAllStr = [
        isVi
            ? '=== BỘ CÀI ĐẶT CODEVISTA (30 GIÂY) ==='
            : '=== CODEVISTA QUICK SETUP KIT (30 SECONDS) ===',
        credsText,
        '',
        isVi
            ? '--- Lưu vào ~/.config/codevista/codevista.json (hoặc thư mục gốc dự án) ---'
            : '--- Save to ~/.config/codevista/codevista.json (or project root) ---',
        codevistaJsonStr,
        '',
        isVi ? '--- Chạy lệnh kiểm tra nhanh ---' : '--- Quick CLI Verification ---',
        cliCommandsStr
    ].join('\n');
    return {
        origin,
        projectId: cleanProject,
        credsText,
        codevistaJsonStr,
        cliCommandsStr,
        handoverAllStr
    };
}

function buildPresetPreviewInnerHtml(presetName) {
    const key = String(presetName || '').trim().toLowerCase();
    const match = findRoleSpec(key);
    const desc = match ? presetDescription(match) : (PRESET_META[key]?.[activeLocale() === 'vi' ? 'descVi' : 'descEn'] || '');
    const badge = match ? pmPresetMcpBadgeHtml(match) : '';
    const isLegacy = Boolean(match?.is_legacy || key === 'client');
    const defaultCaps = match ? pmStringList(match.capabilities) : [];
    const legacyTag = isLegacy ? `<span class="ges-pmt-pill ges-pmt-pill-warn">${esc(tr('legacyBadge'))}</span>` : '';
    const capsPreview = defaultCaps.length
        ? `<span class="ges-pmt-hint">${esc(tr('rolePreviewCaps'))}: ${esc(defaultCaps.slice(0, 6).join(', '))}${defaultCaps.length > 6 ? ` +${esc(String(defaultCaps.length - 6))}` : ''}</span>`
        : '';
    return `${badge}${legacyTag}${desc ? `<span>${esc(desc)}</span>` : ''}${isLegacy ? `<span class="ges-pmt-hint">${esc(tr('roleLegacyNote'))}</span>` : ''}${capsPreview}`;
}

function updateRolePresetPreviewDom(dlg, prefix, presetName) {
    if (!dlg) return;
    const el = dlg.querySelector(`[data-ges-pmt-${prefix}-preset-preview]`);
    if (!el) return;
    el.innerHTML = buildPresetPreviewInnerHtml(presetName);
}

function updateCreatePresetPreviewDom(dlg, presetName) {
    updateRolePresetPreviewDom(dlg, 'create', presetName);
}

function renderInlineCapsPanelHtml(prefix, m) {
    const defaults = pmUniqueStrings(m.capsDefault || []);
    const selected = m.capsSelected instanceof Set ? m.capsSelected : new Set(m.capsSelected || []);
    const diff = pmComputeCapsDiff(defaults, selected);
    const addedSet = new Set(diff.added);
    const removedSet = new Set(diff.removed);
    const isAdmin = isAdminAccount();
    const catalog = pmBuildCatalogWithExtras(state.permissionCatalog, [
        ...defaults,
        ...Array.from(selected)
    ]);
    const groups = pmGroupPermissions(catalog, { includeAdminOnly: isAdmin });
    const diffBadgeHtml = diff.customized
        ? `<span class="ges-badge-custom" data-ges-pmt-caps-diff="${esc(prefix)}">${esc(tr('capsDiffBadge', { added: diff.added.length, removed: diff.removed.length }))}</span>`
        : `<span class="ges-badge-system" data-ges-pmt-caps-diff="${esc(prefix)}">${esc(tr('permissionsRoleDefault'))}</span>`;
    const addedChips = diff.added.map(id => `<span class="ges-pmt-pill ges-pmt-pill-ok">+${esc(id)}</span>`).join('');
    const removedChips = diff.removed.map(id => `<span class="ges-pmt-pill ges-pmt-pill-danger">-${esc(id)}</span>`).join('');
    const gridHtml = groups.length === 0
        ? `<div class="ges-pmt-placeholder">${esc(tr('permissionsNoItems'))}</div>`
        : `<div class="ges-perm-grid">${groups.map(({ label, items }) => `
            <fieldset class="ges-perm-group">
                <legend class="ges-perm-group-title">${esc(label)} (${esc(String(items.length))})</legend>
                ${items.map((item) => {
                    const checked = selected.has(item.id);
                    const isAdded = addedSet.has(item.id);
                    const isRemoved = removedSet.has(item.id);
                    const lock = isCapLockedForActor(item);
                    const itemCls = `ges-perm-item${isAdded ? ' is-added' : ''}${isRemoved ? ' is-removed' : ''}${lock.locked ? ' is-locked' : ''}`;
                    const badgeText = isAdded
                        ? `+${tr('permissionsAdded')}`
                        : (isRemoved ? `-${tr('permissionsRemoved')}` : '');
                    const titleAttr = lock.locked ? ` title="${esc(lock.reason)}"` : '';
                    return `
                        <label class="${itemCls}" data-ges-pmt-inline-cap-item="${esc(item.id)}" data-prefix="${esc(prefix)}"${titleAttr}>
                            <input type="checkbox" data-ges-pmt-inline-cap-checkbox data-prefix="${esc(prefix)}" data-cap-id="${esc(item.id)}" ${checked ? 'checked' : ''} ${lock.locked ? 'disabled' : ''}>
                            <span class="ges-pmt-perm-text">
                                <span>
                                    ${esc(item.label || item.id)}
                                    ${item.admin_only ? `<span class="ges-pmt-admin-tag">${esc(tr('capAdminTag'))}</span>` : ''}
                                    ${lock.locked ? `<i class="fa-solid fa-lock ges-pmt-lock-icon" aria-hidden="true"></i>` : ''}
                                </span>
                                <span class="ges-pmt-mono">${esc(item.id)}</span>
                                <span class="ges-pmt-pill ges-pmt-pill-info" data-ges-pmt-inline-cap-badge="${esc(item.id)}"${badgeText ? '' : ' hidden'}>${esc(badgeText)}</span>
                            </span>
                        </label>
                    `;
                }).join('')}
            </fieldset>
        `).join('')}</div>`;
    return `
        <details id="ges-pmt-${esc(prefix)}-caps-panel" class="ges-advanced-fieldset" open>
            <summary>
                <span>${esc(tr('inlineCapsHeading'))}</span>
                <span class="ges-pmt-count-badge" data-ges-pmt-caps-count="${esc(prefix)}">${esc(String(selected.size))}</span>
                ${diffBadgeHtml}
            </summary>
            <div class="ges-advanced-body">
                <div class="ges-pmt-caps-head">
                    <span class="ges-pmt-hint">${esc(tr('inlineCapsHint'))}</span>
                    <button type="button" class="ges-pmt-btn ges-pmt-btn-sm" data-ges-pmt-modal-action="${esc(prefix)}-reset-caps">
                        <i class="fa-solid fa-rotate-left" aria-hidden="true"></i> ${esc(tr('capsResetToDefault'))}
                    </button>
                </div>
                ${!isAdmin ? `<div class="ges-pmt-alert-info"><i class="fa-solid fa-lock" aria-hidden="true"></i> ${esc(tr('inlineCapsPmLockNotice'))}</div>` : ''}
                <div class="ges-pmt-chip-row" data-ges-pmt-caps-diff-chips="${esc(prefix)}"${diff.customized ? '' : ' hidden'}>
                    ${addedChips}${removedChips}
                </div>
                <div class="ges-pmt-caps-scroll">${gridHtml}</div>
            </div>
        </details>
    `;
}

function syncInlineCapsDom(dlg, prefix, m) {
    if (!dlg || !m) return;
    const defaults = pmUniqueStrings(m.capsDefault || []);
    const selected = m.capsSelected instanceof Set ? m.capsSelected : new Set(m.capsSelected || []);
    const diff = pmComputeCapsDiff(defaults, selected);
    const addedSet = new Set(diff.added);
    const removedSet = new Set(diff.removed);

    dlg.querySelectorAll(`[data-ges-pmt-inline-cap-checkbox][data-prefix="${prefix}"]`).forEach((cb) => {
        const capId = String(cb.getAttribute('data-cap-id') || '').trim();
        cb.checked = selected.has(capId);
    });
    dlg.querySelectorAll(`[data-ges-pmt-inline-cap-item][data-prefix="${prefix}"]`).forEach((label) => {
        const capId = String(label.getAttribute('data-ges-pmt-inline-cap-item') || '').trim();
        const isAdded = addedSet.has(capId);
        const isRemoved = removedSet.has(capId);
        label.classList.toggle('is-added', isAdded);
        label.classList.toggle('is-removed', isRemoved);
        const badge = label.querySelector('[data-ges-pmt-inline-cap-badge]');
        if (badge) {
            const text = isAdded ? `+${tr('permissionsAdded')}` : (isRemoved ? `-${tr('permissionsRemoved')}` : '');
            badge.textContent = text;
            if (text) badge.removeAttribute('hidden');
            else badge.setAttribute('hidden', '');
        }
    });
    const countEl = dlg.querySelector(`[data-ges-pmt-caps-count="${prefix}"]`);
    if (countEl) countEl.textContent = String(selected.size);
    const diffEl = dlg.querySelector(`[data-ges-pmt-caps-diff="${prefix}"]`);
    if (diffEl) {
        diffEl.className = diff.customized ? 'ges-badge-custom' : 'ges-badge-system';
        diffEl.textContent = diff.customized
            ? tr('capsDiffBadge', { added: diff.added.length, removed: diff.removed.length })
            : tr('permissionsRoleDefault');
    }
    const chipsEl = dlg.querySelector(`[data-ges-pmt-caps-diff-chips="${prefix}"]`);
    if (chipsEl) {
        const addedChips = diff.added.map(id => `<span class="ges-pmt-pill ges-pmt-pill-ok">+${esc(id)}</span>`).join('');
        const removedChips = diff.removed.map(id => `<span class="ges-pmt-pill ges-pmt-pill-danger">-${esc(id)}</span>`).join('');
        chipsEl.innerHTML = addedChips + removedChips;
        if (diff.customized) chipsEl.removeAttribute('hidden');
        else chipsEl.setAttribute('hidden', '');
    }
}

function syncCreateMcpDom(dlg, m) {
    if (!dlg || !m) return;
    const selected = m.mcpSelected instanceof Set ? m.mcpSelected : new Set(m.mcpSelected || []);
    const isAll = m.mcpMode === 'all';
    dlg.querySelectorAll('[data-ges-pmt-create-mcp-checkbox]').forEach((cb) => {
        const id = String(cb.getAttribute('data-tool-id') || '');
        cb.checked = isAll || (m.mcpMode === 'custom' && selected.has(id));
    });
    const countEl = dlg.querySelector('[data-ges-pmt-create-mcp-count]');
    if (countEl) {
        const visibleCount = pmVisibleMcpCatalog().length;
        const count = isAll ? visibleCount : (m.mcpMode === 'custom' ? selected.size : 0);
        countEl.textContent = String(count);
    }
    const flagEl = dlg.querySelector('[data-ges-pmt-create-mcp-flag]');
    if (flagEl) {
        flagEl.className = m.mcpDirty ? 'ges-badge-custom' : 'ges-badge-system';
        flagEl.textContent = m.mcpDirty ? tr('mcpCustomized') : tr('mcpDefault');
    }
}

function renderSecretBoxHtml(secret) {
    return `
        <div class="ges-pmt-secret-box">
            <div class="ges-pmt-alert-warn">
                <i class="fa-solid fa-triangle-exclamation" aria-hidden="true"></i> ${esc(tr('copyOnceWarning'))}
            </div>
            <code id="ges-pmt-secret-value" class="ges-pmt-secret-code">${esc(secret)}</code>
            <div style="display:flex;justify-content:flex-end;">
                <button type="button" class="ges-pmt-btn ges-pmt-btn-primary ges-pmt-btn-sm" data-ges-pmt-modal-action="copy-secret">
                    <i class="fa-solid fa-copy" aria-hidden="true"></i> ${esc(tr('copyKey'))}
                </button>
            </div>
        </div>
    `;
}

function renderCreateModalHtml(m) {
    const selectedPreset = m.preset || state.selectedPreset || 'developer';
    const defaultProjects = m.allowedProjects ?? defaultProjectValue();
    const policy = state.projectPolicy;
    const ph = (key) => {
        if (!policy) return '';
        const val = policy[key];
        return val === null || val === undefined ? '' : String(val);
    };
    const mcpCatalog = pmVisibleMcpCatalog();
    const mcpGroups = pmMcpGroupsWithItems(mcpCatalog, state.mcpToolGroups);
    const mcpSelected = m.mcpSelected instanceof Set ? m.mcpSelected : new Set(m.mcpSelected || []);
    const mcpMode = m.mcpMode || 'none';
    const mcpAll = mcpMode === 'all';
    const mcpCount = mcpAll ? mcpCatalog.length : (mcpMode === 'custom' ? mcpSelected.size : 0);
    const createMcpGrid = mcpGroups.length === 0
        ? `<div class="ges-pmt-placeholder">${esc(tr('mcpEmpty'))}</div>`
        : `<div class="ges-perm-grid">${mcpGroups.map(({ label, items }) => `
            <div class="ges-perm-group">
                <div class="ges-pmt-preset-head">
                    <h4 class="ges-pmt-section-title">${esc(label)}</h4>
                    <span class="ges-pmt-count-badge">${esc(String(items.length))}</span>
                </div>
                ${items.map((item) => {
                    const checked = mcpAll || (mcpMode === 'custom' && mcpSelected.has(item.id));
                    return `
                        <label class="ges-perm-item ges-mcp-item">
                            <input type="checkbox" data-ges-pmt-create-mcp-checkbox data-tool-id="${esc(item.id)}" ${checked ? 'checked' : ''}>
                            <span class="ges-pmt-perm-text">
                                <span class="ges-mcp-item-head">
                                    <span>${esc(item.label || item.id)}</span>
                                    ${pmMcpAccessBadgeHtml(item.access)}
                                </span>
                                <span class="ges-pmt-mono">${esc(item.id)}</span>
                            </span>
                        </label>
                    `;
                }).join('')}
            </div>
        `).join('')}</div>`;
    return `
        <div class="ges-pmt-modal-inner">
            <div class="ges-pmt-modal-head">
                <div>
                    <h3 class="ges-pmt-modal-title">${esc(tr('createTitle'))}</h3>
                    <p class="ges-pmt-hint" style="margin:0.2rem 0 0 0;">${esc(tr('createHint'))}</p>
                </div>
                <button type="button" class="ges-pmt-btn ges-pmt-btn-sm" data-ges-pmt-modal-action="close" aria-label="${esc(tr('close'))}">
                    <i class="fa-solid fa-xmark" aria-hidden="true"></i>
                </button>
            </div>
            ${defaultProjects ? `<div style="display:flex;align-items:center;gap:0.4rem;flex-wrap:wrap;"><span class="ges-pmt-pill ges-pmt-pill-info"><i class="fa-solid fa-folder" aria-hidden="true"></i> ${esc(tr('project'))}: <code>${esc(defaultProjects)}</code></span></div>` : ''}
            <div data-ges-pmt-modal-error></div>
            <form id="ges-pmt-create-form" data-ges-pmt-modal-form="true" class="ges-pmt-modal-form" autocomplete="off">
                <div class="ges-pmt-form-grid">
                    <div class="ges-pmt-field">
                        <label for="ges-pmt-create-username">${esc(tr('username'))}</label>
                        <input id="ges-pmt-create-username" class="ges-pmt-input" type="text" required placeholder="nguyenvana" autocomplete="off" />
                    </div>
                    <div class="ges-pmt-field">
                        <label for="ges-pmt-create-name-email">${esc(tr('nameOrEmail'))}</label>
                        <input id="ges-pmt-create-name-email" class="ges-pmt-input" type="text"
                            placeholder="${esc(tr('nameOrEmailPlaceholder'))}" autocomplete="off" />
                    </div>
                    <div class="ges-pmt-field" style="grid-column:1 / -1;">
                        <label for="ges-pmt-create-preset">${esc(tr('roleAndMcp'))}</label>
                        <select id="ges-pmt-create-preset" class="ges-pmt-select">
                            ${renderPresetSelectOptions(selectedPreset)}
                        </select>
                        <div class="ges-pmt-preset-preview" data-ges-pmt-create-preset-preview>
                            ${buildPresetPreviewInnerHtml(selectedPreset)}
                        </div>
                    </div>
                    <div class="ges-pmt-field" style="grid-column:1 / -1;">
                        <label for="ges-pmt-create-password">${esc(tr('tempPassword'))}</label>
                        <div class="ges-pmt-pw-row">
                            <input id="ges-pmt-create-password" class="ges-pmt-input" type="password" required minlength="8" autocomplete="new-password" />
                            <button type="button" class="ges-pmt-btn ges-pmt-btn-sm" data-ges-pmt-modal-action="toggle-password">
                                ${esc(tr('showPassword'))}
                            </button>
                            <button type="button" class="ges-pmt-btn ges-pmt-btn-sm" data-ges-pmt-modal-action="generate-password">
                                <i class="fa-solid fa-wand-magic-sparkles" aria-hidden="true"></i> ${esc(tr('generatePassword'))}
                            </button>
                        </div>
                    </div>
                    <div class="ges-pmt-field ges-pmt-auto-pat-box" style="grid-column:1 / -1;">
                        <label class="ges-pmt-check-row" for="ges-pmt-create-issue-pat">
                            <input id="ges-pmt-create-issue-pat" type="checkbox" ${m.issuePat ? 'checked' : ''} />
                            <strong>${esc(tr('issuePat'))}</strong>
                        </label>
                    </div>
                </div>
                ${renderInlineCapsPanelHtml('create', m)}
                <details id="ges-pmt-create-advanced" class="ges-advanced-fieldset"${!defaultProjects ? ' open' : ''}>
                    <summary>${esc(tr('advancedSectionSummary'))}</summary>
                    <div class="ges-advanced-body">
                        ${renderPolicyCeilingHtml(policy)}
                        <div class="ges-pmt-form-grid">
                            <div class="ges-pmt-field" style="grid-column:1 / -1;">
                                <label for="ges-pmt-create-projects">${esc(tr('allowedProjects'))}</label>
                                <input id="ges-pmt-create-projects" class="ges-pmt-input" type="text"
                                    value="${esc(defaultProjects)}" placeholder="project-a, project-b" autocomplete="off" />
                                <span class="ges-pmt-hint">${esc(tr('allowedProjectsHint'))}</span>
                            </div>
                            <div class="ges-pmt-field">
                                <label for="ges-pmt-create-email">${esc(tr('email'))}</label>
                                <input id="ges-pmt-create-email" class="ges-pmt-input" type="email" autocomplete="off" />
                            </div>
                            <div class="ges-pmt-field">
                                <label for="ges-pmt-create-pat-ttl">${esc(tr('patTtl'))}</label>
                                <input id="ges-pmt-create-pat-ttl" class="ges-pmt-input" type="number" min="1" step="1"
                                    placeholder="${esc(ph('max_key_ttl_days'))}" />
                                <span class="ges-pmt-hint">${esc(tr('patTtlHint'))}</span>
                            </div>
                            <div class="ges-pmt-field">
                                <label for="ges-pmt-create-rpm">${esc(tr('maxRpm'))}</label>
                                <input id="ges-pmt-create-rpm" class="ges-pmt-input" type="number" min="0" step="1"
                                    placeholder="${esc(ph('max_rpm_limit'))}" />
                            </div>
                            <div class="ges-pmt-field">
                                <label for="ges-pmt-create-tpm">${esc(tr('maxTpm'))}</label>
                                <input id="ges-pmt-create-tpm" class="ges-pmt-input" type="number" min="0" step="1"
                                    placeholder="${esc(ph('max_tpm_limit'))}" />
                            </div>
                            <div class="ges-pmt-field">
                                <label for="ges-pmt-create-daily">${esc(tr('maxDaily'))}</label>
                                <input id="ges-pmt-create-daily" class="ges-pmt-input" type="number" min="0" step="1"
                                    placeholder="${esc(ph('max_daily_token_limit'))}" />
                            </div>
                            <div class="ges-pmt-field">
                                <label for="ges-pmt-create-concurrent">${esc(tr('maxConcurrent'))}</label>
                                <input id="ges-pmt-create-concurrent" class="ges-pmt-input" type="number" min="0" step="1"
                                    placeholder="${esc(ph('max_concurrent_requests'))}" />
                            </div>
                            <div class="ges-pmt-field">
                                <label for="ges-pmt-create-max-queued">${esc(tr('maxQueuedRequests'))}</label>
                                <input id="ges-pmt-create-max-queued" class="ges-pmt-input" type="number" min="0" step="1"
                                    placeholder="${esc(ph('max_queued_per_user'))}" />
                            </div>
                            <div class="ges-pmt-field">
                                <label for="ges-pmt-create-min-interval">${esc(tr('minRequestIntervalMs'))}</label>
                                <input id="ges-pmt-create-min-interval" class="ges-pmt-input" type="number" min="0" step="1"
                                    placeholder="${esc(ph('min_request_interval_ms'))}" />
                            </div>
                            <div class="ges-pmt-field" style="grid-column:1 / -1;">
                                <label for="ges-pmt-create-models">${esc(tr('allowedModels'))}</label>
                                <input id="ges-pmt-create-models" class="ges-pmt-input" type="text"
                                    placeholder="ges-coder-fast, ges-embed" autocomplete="off" />
                                <span class="ges-pmt-hint">${esc(tr('allowedModelsHint'))}</span>
                            </div>
                        </div>
                        <div class="ges-pmt-card ges-mcp-picker">
                            <div class="ges-pmt-preset-head">
                                <div>
                                    <h4 class="ges-pmt-section-title">${esc(tr('mcpHeading'))}</h4>
                                    <div class="ges-pmt-hint">${esc(tr('advancedCustomMcpHint'))}</div>
                                </div>
                                <div style="display:flex;align-items:center;gap:0.35rem;flex-wrap:wrap;">
                                    <span class="${m.mcpDirty ? 'ges-badge-custom' : 'ges-badge-system'}" data-ges-pmt-create-mcp-flag>${esc(m.mcpDirty ? tr('mcpCustomized') : tr('mcpDefault'))}</span>
                                    <span class="ges-pmt-count-badge" data-ges-pmt-create-mcp-count>${esc(String(mcpCount))}</span>
                                </div>
                            </div>
                            <div class="ges-mcp-quick" style="display:flex;gap:0.35rem;flex-wrap:wrap;">
                                <button type="button" class="ges-pmt-btn ges-pmt-btn-sm" data-ges-pmt-modal-action="create-mcp-quick" data-mcp-mode="all">
                                    <i class="fa-solid fa-asterisk" aria-hidden="true"></i> ${esc(tr('mcpSelectAll'))}
                                </button>
                                <button type="button" class="ges-pmt-btn ges-pmt-btn-sm" data-ges-pmt-modal-action="create-mcp-quick" data-mcp-mode="read">
                                    <i class="fa-solid fa-eye" aria-hidden="true"></i> ${esc(tr('mcpReadOnly'))}
                                </button>
                                <button type="button" class="ges-pmt-btn ges-pmt-btn-sm" data-ges-pmt-modal-action="create-mcp-quick" data-mcp-mode="none">
                                    <i class="fa-solid fa-ban" aria-hidden="true"></i> ${esc(tr('mcpClear'))}
                                </button>
                            </div>
                            ${createMcpGrid}
                        </div>
                    </div>
                </details>
                <div class="ges-pmt-form-actions">
                    <button type="button" class="ges-pmt-btn" data-ges-pmt-modal-action="close">${esc(tr('cancel'))}</button>
                    <button type="submit" class="ges-pmt-btn ges-pmt-btn-primary">
                        <i class="fa-solid fa-user-plus" aria-hidden="true"></i> ${esc(tr('createSubmit'))}
                    </button>
                </div>
            </form>
        </div>
    `;
}

function renderEditModalHtml(m) {
    const u = m.user || {};
    const lp = u.llm_policy || {};
    const selectedPreset = m.preset || u.role_preset || '';
    const projectsText = Array.isArray(u.allowed_projects) ? u.allowed_projects.join(', ') : String(u.allowed_projects || '');
    const modelsText = Array.isArray(lp.allowed_models) ? lp.allowed_models.join(', ') : '';
    const valAttr = (v) => (v === null || v === undefined ? '' : String(v));
    return `
        <div class="ges-pmt-modal-inner">
            <div class="ges-pmt-modal-head">
                <h3 class="ges-pmt-modal-title">${esc(tr('editTitle'))} — <code>${esc(u.username || '')}</code></h3>
                <button type="button" class="ges-pmt-btn ges-pmt-btn-sm" data-ges-pmt-modal-action="close" aria-label="${esc(tr('close'))}">
                    <i class="fa-solid fa-xmark" aria-hidden="true"></i>
                </button>
            </div>
            ${renderPolicyCeilingHtml(state.projectPolicy)}
            <div data-ges-pmt-modal-error></div>
            <form id="ges-pmt-edit-form" data-ges-pmt-modal-form="true" class="ges-pmt-modal-form" autocomplete="off">
                <div class="ges-pmt-form-grid">
                    <div class="ges-pmt-field">
                        <label for="ges-pmt-edit-display-name">${esc(tr('displayName'))}</label>
                        <input id="ges-pmt-edit-display-name" class="ges-pmt-input" type="text" value="${esc(u.display_name || '')}" />
                    </div>
                    <div class="ges-pmt-field">
                        <label for="ges-pmt-edit-email">${esc(tr('email'))}</label>
                        <input id="ges-pmt-edit-email" class="ges-pmt-input" type="email" value="${esc(u.email || '')}" />
                    </div>
                    <div class="ges-pmt-field" style="grid-column:1 / -1;">
                        <label for="ges-pmt-edit-preset">${esc(tr('rolePreset'))}</label>
                        <select id="ges-pmt-edit-preset" class="ges-pmt-select">
                            ${renderPresetSelectOptions(selectedPreset)}
                        </select>
                        <div class="ges-pmt-preset-preview" data-ges-pmt-edit-preset-preview>
                            ${buildPresetPreviewInnerHtml(selectedPreset)}
                        </div>
                    </div>
                    <div class="ges-pmt-field" style="grid-column:1 / -1;">
                        <label for="ges-pmt-edit-projects">${esc(tr('allowedProjects'))}</label>
                        <input id="ges-pmt-edit-projects" class="ges-pmt-input" type="text" value="${esc(projectsText)}" />
                        <span class="ges-pmt-hint">${esc(tr('allowedProjectsHint'))}</span>
                    </div>
                </div>
                ${renderInlineCapsPanelHtml('edit', m)}
                <h4 class="ges-pmt-section-title">${esc(tr('quotaLimits'))}</h4>
                <div class="ges-pmt-form-grid">
                    <div class="ges-pmt-field">
                        <label for="ges-pmt-edit-rpm">${esc(tr('maxRpm'))}</label>
                        <input id="ges-pmt-edit-rpm" class="ges-pmt-input" type="number" min="0" step="1" value="${esc(valAttr(lp.rpm_limit))}" />
                    </div>
                    <div class="ges-pmt-field">
                        <label for="ges-pmt-edit-tpm">${esc(tr('maxTpm'))}</label>
                        <input id="ges-pmt-edit-tpm" class="ges-pmt-input" type="number" min="0" step="1" value="${esc(valAttr(lp.tpm_limit))}" />
                    </div>
                    <div class="ges-pmt-field">
                        <label for="ges-pmt-edit-daily">${esc(tr('maxDaily'))}</label>
                        <input id="ges-pmt-edit-daily" class="ges-pmt-input" type="number" min="0" step="1" value="${esc(valAttr(lp.daily_token_limit))}" />
                    </div>
                    <div class="ges-pmt-field">
                        <label for="ges-pmt-edit-concurrent">${esc(tr('maxConcurrent'))}</label>
                        <input id="ges-pmt-edit-concurrent" class="ges-pmt-input" type="number" min="0" step="1" value="${esc(valAttr(lp.max_concurrent_requests))}" />
                    </div>
                    <div class="ges-pmt-field">
                        <label for="ges-pmt-edit-max-queued">${esc(tr('maxQueuedRequests'))}</label>
                        <input id="ges-pmt-edit-max-queued" class="ges-pmt-input" type="number" min="0" step="1" value="${esc(valAttr(lp.max_queued_requests))}" />
                    </div>
                    <div class="ges-pmt-field">
                        <label for="ges-pmt-edit-min-interval">${esc(tr('minRequestIntervalMs'))}</label>
                        <input id="ges-pmt-edit-min-interval" class="ges-pmt-input" type="number" min="0" step="1" value="${esc(valAttr(lp.min_request_interval_ms))}" />
                    </div>
                    <div class="ges-pmt-field" style="grid-column:1 / -1;">
                        <label for="ges-pmt-edit-models">${esc(tr('allowedModels'))}</label>
                        <input id="ges-pmt-edit-models" class="ges-pmt-input" type="text" value="${esc(modelsText)}" />
                        <span class="ges-pmt-hint">${esc(tr('allowedModelsHint'))}</span>
                    </div>
                </div>
                <div class="ges-pmt-form-actions">
                    <button type="button" class="ges-pmt-btn" data-ges-pmt-modal-action="close">${esc(tr('cancel'))}</button>
                    <button type="submit" class="ges-pmt-btn ges-pmt-btn-primary">
                        <i class="fa-solid fa-floppy-disk" aria-hidden="true"></i> ${esc(tr('editSubmit'))}
                    </button>
                </div>
            </form>
        </div>
    `;
}

function renderRoleFormModalHtml(m) {
    const isEdit = m.type === 'role-edit';
    const r = m.role || {};
    const selCaps = m.capabilities instanceof Set ? m.capabilities : new Set(m.capabilities || []);
    const catalog = pmBuildCatalogWithExtras(state.permissionCatalog, Array.from(selCaps));
    const groups = pmGroupPermissions(catalog, { includeAdminOnly: true });
    const baseRole = String(r.base_role || 'collaborator');
    return `
        <div class="ges-pmt-modal-inner">
            <div class="ges-pmt-modal-head">
                <h3 class="ges-pmt-modal-title">${esc(isEdit ? `${tr('roleModalEditTitle')} — ${r.role_id || ''}` : tr('roleModalCreateTitle'))}</h3>
                <button type="button" class="ges-pmt-btn ges-pmt-btn-sm" data-ges-pmt-modal-action="close" aria-label="${esc(tr('close'))}">
                    <i class="fa-solid fa-xmark" aria-hidden="true"></i>
                </button>
            </div>
            <div data-ges-pmt-modal-error></div>
            <form id="ges-pmt-role-form" data-ges-pmt-modal-form="true" class="ges-pmt-modal-form" autocomplete="off">
                <div class="ges-pmt-form-grid">
                    <div class="ges-pmt-field">
                        <label for="ges-pmt-role-id">${esc(tr('roleIdLabel'))}</label>
                        <input id="ges-pmt-role-id" class="ges-pmt-input" type="text" value="${esc(r.role_id || '')}" ${isEdit ? 'disabled' : 'required'} pattern="[a-z][a-z0-9_-]{1,31}" placeholder="security_lead" />
                    </div>
                    <div class="ges-pmt-field">
                        <label for="ges-pmt-role-display-name">${esc(tr('roleDisplayNameLabel'))}</label>
                        <input id="ges-pmt-role-display-name" class="ges-pmt-input" type="text" value="${esc(r.display_name || '')}" required placeholder="Security Lead" />
                    </div>
                    <div class="ges-pmt-field">
                        <label for="ges-pmt-role-base">${esc(tr('roleBaseLabel'))}</label>
                        <select id="ges-pmt-role-base" class="ges-pmt-select">
                            <option value="reader" ${baseRole === 'reader' ? 'selected' : ''}>reader</option>
                            <option value="collaborator" ${baseRole === 'collaborator' ? 'selected' : ''}>collaborator</option>
                            <option value="admin" ${baseRole === 'admin' ? 'selected' : ''}>admin</option>
                        </select>
                    </div>
                    <div class="ges-pmt-field">
                        <label for="ges-pmt-role-default-route">${esc(tr('roleDefaultRouteLabel'))}</label>
                        <input id="ges-pmt-role-default-route" class="ges-pmt-input" type="text" value="${esc(r.default_route || '/app/overview')}" />
                    </div>
                    <div class="ges-pmt-field" style="grid-column:1 / -1;">
                        <label for="ges-pmt-role-description">${esc(tr('roleDescLabel'))}</label>
                        <input id="ges-pmt-role-description" class="ges-pmt-input" type="text" value="${esc(r.description || '')}" />
                    </div>
                    <label class="ges-pmt-check-row" for="ges-pmt-role-pm-creatable">
                        <input id="ges-pmt-role-pm-creatable" type="checkbox" ${r.creatable_by_pm ? 'checked' : ''} />
                        <span>${esc(tr('roleCreatableByPmLabel'))}</span>
                    </label>
                    <label class="ges-pmt-check-row" for="ges-pmt-role-llm-enabled">
                        <input id="ges-pmt-role-llm-enabled" type="checkbox" ${r.llm_enabled !== false ? 'checked' : ''} />
                        <span>${esc(tr('roleLlmEnabledLabel'))}</span>
                    </label>
                </div>
                <div class="ges-pmt-caps-head">
                    <h4 class="ges-pmt-section-title">${esc(tr('capabilities'))}</h4>
                    <span class="ges-pmt-count-badge" data-ges-pmt-role-caps-count>${esc(String(selCaps.size))}</span>
                </div>
                <div class="ges-pmt-caps-scroll">
                    <div class="ges-perm-grid">
                        ${groups.map(({ label, items }) => `
                            <fieldset class="ges-perm-group">
                                <legend class="ges-perm-group-title">${esc(label)} (${esc(String(items.length))})</legend>
                                ${items.map(item => `
                                    <label class="ges-perm-item">
                                        <input type="checkbox" data-ges-pmt-role-cap-checkbox data-cap-id="${esc(item.id)}" ${selCaps.has(item.id) ? 'checked' : ''}>
                                        <span class="ges-pmt-perm-text">
                                            <span>${esc(item.label || item.id)} ${item.admin_only ? `<span class="ges-pmt-admin-tag">${esc(tr('capAdminTag'))}</span>` : ''}</span>
                                            <span class="ges-pmt-mono">${esc(item.id)}</span>
                                        </span>
                                    </label>
                                `).join('')}
                            </fieldset>
                        `).join('')}
                    </div>
                </div>
                <div class="ges-pmt-form-actions">
                    <button type="button" class="ges-pmt-btn" data-ges-pmt-modal-action="close">${esc(tr('cancel'))}</button>
                    <button type="submit" class="ges-pmt-btn ges-pmt-btn-primary">
                        <i class="fa-solid fa-floppy-disk" aria-hidden="true"></i> ${esc(tr('save'))}
                    </button>
                </div>
            </form>
        </div>
    `;
}

function renderResetModalHtml(m) {
    return `
        <div class="ges-pmt-modal-inner">
            <div class="ges-pmt-modal-head">
                <h3 class="ges-pmt-modal-title">${esc(tr('resetTitle'))} — <code>${esc(m.username || '')}</code></h3>
                <button type="button" class="ges-pmt-btn ges-pmt-btn-sm" data-ges-pmt-modal-action="close" aria-label="${esc(tr('close'))}">
                    <i class="fa-solid fa-xmark" aria-hidden="true"></i>
                </button>
            </div>
            <div data-ges-pmt-modal-error></div>
            <form id="ges-pmt-reset-form" data-ges-pmt-modal-form="true" class="ges-pmt-modal-form" autocomplete="off">
                <div class="ges-pmt-form-grid">
                    <div class="ges-pmt-field">
                        <label for="ges-pmt-reset-password">${esc(tr('newPassword'))}</label>
                        <input id="ges-pmt-reset-password" class="ges-pmt-input" type="password" required minlength="8" autocomplete="new-password" />
                    </div>
                    <div class="ges-pmt-field">
                        <label for="ges-pmt-reset-confirm">${esc(tr('confirmPassword'))}</label>
                        <input id="ges-pmt-reset-confirm" class="ges-pmt-input" type="password" required minlength="8" autocomplete="new-password" />
                    </div>
                </div>
                <label class="ges-pmt-check-row" for="ges-pmt-reset-revoke">
                    <input id="ges-pmt-reset-revoke" type="checkbox" checked />
                    <span>${esc(tr('revokeSessions'))}</span>
                </label>
                <div class="ges-pmt-form-actions">
                    <button type="button" class="ges-pmt-btn" data-ges-pmt-modal-action="close">${esc(tr('cancel'))}</button>
                    <button type="submit" class="ges-pmt-btn ges-pmt-btn-primary">
                        <i class="fa-solid fa-key" aria-hidden="true"></i> ${esc(tr('resetSubmit'))}
                    </button>
                </div>
            </form>
        </div>
    `;
}

function renderOffboardModalHtml(m) {
    return `
        <div class="ges-pmt-modal-inner">
            <div class="ges-pmt-modal-head">
                <h3 class="ges-pmt-modal-title">
                    <i class="fa-solid fa-user-slash" aria-hidden="true" style="color:var(--danger);"></i>
                    ${esc(tr('offboardTitle'))} — <code>${esc(m.username || '')}</code>
                </h3>
                <button type="button" class="ges-pmt-btn ges-pmt-btn-sm" data-ges-pmt-modal-action="close" aria-label="${esc(tr('close'))}">
                    <i class="fa-solid fa-xmark" aria-hidden="true"></i>
                </button>
            </div>
            <div class="ges-pmt-alert-err">
                <i class="fa-solid fa-triangle-exclamation" aria-hidden="true"></i> ${esc(tr('offboardWarning'))}
            </div>
            <div data-ges-pmt-modal-error></div>
            <form id="ges-pmt-offboard-form" data-ges-pmt-modal-form="true" class="ges-pmt-modal-form">
                <div class="ges-pmt-field">
                    <label for="ges-pmt-offboard-reason">${esc(tr('offboardReason'))}</label>
                    <textarea id="ges-pmt-offboard-reason" class="ges-pmt-textarea"></textarea>
                </div>
                <div class="ges-pmt-form-actions">
                    <button type="button" class="ges-pmt-btn" data-ges-pmt-modal-action="close">${esc(tr('cancel'))}</button>
                    <button type="submit" class="ges-pmt-btn ges-pmt-btn-danger">
                        <i class="fa-solid fa-user-slash" aria-hidden="true"></i> ${esc(tr('offboardConfirm'))}
                    </button>
                </div>
            </form>
        </div>
    `;
}

function renderOffboardResultModalHtml(m) {
    const counts = m.counts || {};
    const rows = [
        ['sessions_revoked', tr('revokeSessionsCount')],
        ['api_keys_revoked', tr('apiKeysRevoked')],
        ['refresh_tokens_revoked', tr('refreshTokensRevoked')],
        ['gateway_keys_revoked', tr('gatewayKeysRevoked')],
        ['oauth_codes_invalidated', tr('oauthCodesInvalidated')],
        ['device_codes_denied', tr('deviceCodesDenied')],
        ['active_streams_cancelled', tr('streamsCancelled')]
    ];
    return `
        <div class="ges-pmt-modal-inner">
            <div class="ges-pmt-modal-head">
                <h3 class="ges-pmt-modal-title">${esc(tr('offboardResultTitle'))} — <code>${esc(m.username || '')}</code></h3>
                <button type="button" class="ges-pmt-btn ges-pmt-btn-sm" data-ges-pmt-modal-action="close" aria-label="${esc(tr('close'))}">
                    <i class="fa-solid fa-xmark" aria-hidden="true"></i>
                </button>
            </div>
            <div class="ges-pmt-alert-info">
                <i class="fa-solid fa-circle-check" aria-hidden="true"></i> ${esc(tr('offboardSuccess'))}
            </div>
            <table class="ges-pmt-count-table">
                <tbody>
                    ${rows.map(([key, label]) => `
                        <tr>
                            <td>${esc(label)}</td>
                            <td>${esc(formatNumber(counts[key] ?? 0))}</td>
                        </tr>
                    `).join('')}
                </tbody>
            </table>
            <div class="ges-pmt-form-actions">
                <button type="button" class="ges-pmt-btn ges-pmt-btn-primary" data-ges-pmt-modal-action="close">
                    ${esc(tr('offboardResultClose'))}
                </button>
            </div>
        </div>
    `;
}

function renderSecretModalHtml(m) {
    const kit = buildCodeVistaHandoverKit({
        username: m.username || '',
        tempPassword: m.tempPassword || '',
        rolePreset: m.rolePreset || 'developer',
        projectId: m.projectId || defaultProjectValue() || 'default',
        secret: m.secret || ''
    });
    m.kit = kit;
    return `
        <div class="ges-pmt-modal-inner">
            <div class="ges-pmt-modal-head">
                <div>
                    <h3 class="ges-pmt-modal-title">
                        <i class="fa-solid fa-rocket" aria-hidden="true" style="color:var(--brand);"></i>
                        ${esc(tr('handoverTitle'))}
                    </h3>
                </div>
                <button type="button" class="ges-pmt-btn ges-pmt-btn-sm" data-ges-pmt-modal-action="close" aria-label="${esc(tr('close'))}">
                    <i class="fa-solid fa-xmark" aria-hidden="true"></i>
                </button>
            </div>
            <div class="ges-pmt-alert-warn">
                <i class="fa-solid fa-triangle-exclamation" aria-hidden="true"></i> ${esc(tr('handoverWarning'))}
            </div>
            <div class="ges-pmt-handover-section">
                <div class="ges-pmt-handover-head">
                    <h4 class="ges-pmt-section-title">${esc(tr('handoverCredsTitle'))}</h4>
                    <div style="display:flex;gap:0.35rem;flex-wrap:wrap;">
                        <button type="button" class="ges-pmt-btn ges-pmt-btn-sm" data-ges-pmt-modal-action="copy-creds">
                            <i class="fa-solid fa-copy" aria-hidden="true"></i> ${esc(tr('handoverCopyCreds'))}
                        </button>
                        <button type="button" class="ges-pmt-btn ges-pmt-btn-sm" data-ges-pmt-modal-action="copy-secret">
                            <i class="fa-solid fa-key" aria-hidden="true"></i> ${esc(tr('copyKey'))}
                        </button>
                    </div>
                </div>
                <div class="ges-pmt-handover-kv">
                    <div><span>${esc(tr('username'))}</span><code>${esc(m.username || '')}</code></div>
                    ${m.tempPassword ? `<div><span>${esc(tr('tempPassword'))}</span><code>${esc(m.tempPassword)}</code></div>` : ''}
                    <div><span>${esc(tr('rolePreset'))}</span><code>${esc(presetDisplay(m.rolePreset))} (${esc(m.rolePreset || 'developer')})</code></div>
                    <div><span>${esc(tr('project'))}</span><code>${esc(kit.projectId)}</code></div>
                </div>
                <div>
                    <span class="ges-pmt-hint">${esc(tr('handoverTokenLabel'))}</span>
                    <code id="ges-pmt-secret-value" class="ges-pmt-secret-code">${esc(m.secret || '')}</code>
                </div>
                ${m.tempPassword ? `<span class="ges-pmt-hint">${esc(tr('handoverTempPwNote'))}</span>` : ''}
            </div>
            <div class="ges-pmt-handover-section">
                <div class="ges-pmt-handover-head">
                    <h4 class="ges-pmt-section-title">${esc(tr('handoverCodevistaTitle'))}</h4>
                    <button type="button" class="ges-pmt-btn ges-pmt-btn-sm" data-ges-pmt-modal-action="copy-codevista">
                        <i class="fa-solid fa-copy" aria-hidden="true"></i> ${esc(tr('handoverCopyJson'))}
                    </button>
                </div>
                <span class="ges-pmt-hint">${esc(tr('handoverSaveHint'))}</span>
                <pre class="ges-pmt-code-block"><code>${esc(kit.codevistaJsonStr)}</code></pre>
            </div>
            <div class="ges-pmt-handover-section">
                <div class="ges-pmt-handover-head">
                    <h4 class="ges-pmt-section-title">${esc(tr('handoverCliTitle'))}</h4>
                    <button type="button" class="ges-pmt-btn ges-pmt-btn-sm" data-ges-pmt-modal-action="copy-cli">
                        <i class="fa-solid fa-terminal" aria-hidden="true"></i> ${esc(tr('handoverCopyCli'))}
                    </button>
                </div>
                <pre class="ges-pmt-code-block"><code>${esc(kit.cliCommandsStr)}</code></pre>
            </div>
            <div class="ges-pmt-form-actions">
                <button type="button" class="ges-pmt-btn" data-ges-pmt-modal-action="close">${esc(tr('close'))}</button>
                <button type="button" class="ges-pmt-btn ges-pmt-btn-primary" data-ges-pmt-modal-action="copy-all-kit">
                    <i class="fa-solid fa-clipboard-check" aria-hidden="true"></i> ${esc(tr('handoverCopyAll'))}
                </button>
            </div>
        </div>
    `;
}

function pmRolePresetCapabilities(rolePreset) {
    const match = findRoleSpec(rolePreset);
    return match ? pmStringList(match.capabilities) : [];
}

function pmNormalizeUserPermissionsPayload(data, username, fallbackRolePreset) {
    const src = data && typeof data === 'object' ? data : {};
    const catalogRaw = src.permission_catalog ?? src.catalog ?? src.permissions_catalog
        ?? src.available_permissions ?? src.all_permissions ?? null;
    if (catalogRaw) {
        const normalizedCatalog = pmNormalizeCatalog(catalogRaw);
        if (normalizedCatalog.length) state.permissionCatalog = normalizedCatalog;
    }
    const pickList = (keys) => {
        for (const key of keys) {
            if (Array.isArray(src[key])) return pmStringList(src[key]);
            if (typeof src[key] === 'string' && src[key].trim()) {
                try {
                    const parsed = JSON.parse(src[key]);
                    if (Array.isArray(parsed)) return pmStringList(parsed);
                } catch (_) {
                    // Ignore malformed JSON string values.
                }
            }
        }
        return null;
    };
    const rolePreset = String(
        src.role_preset ?? src.role ?? src.preset ?? fallbackRolePreset ?? ''
    ).trim();
    let roleDefault = pickList([
        'role_default_capabilities',
        'default_capabilities',
        'role_capabilities',
        'default_permissions',
        'role_permissions',
        'role_default',
        'defaults'
    ]);
    if (roleDefault === null) {
        const presetCaps = pmRolePresetCapabilities(rolePreset);
        roleDefault = presetCaps.length ? presetCaps : [];
    }
    const customCaps = pickList(['custom_capabilities', 'custom_permissions']);
    let effective = pickList([
        'effective_capabilities',
        'capabilities',
        'permissions',
        'granted_capabilities',
        'effective_permissions'
    ]);
    const customizedFlagRaw = src.customized ?? src.is_customized;
    const customizedFlag = customizedFlagRaw === undefined || customizedFlagRaw === null
        ? null
        : pmPermFlag(customizedFlagRaw, false);
    if (customCaps !== null && (customizedFlag === true || effective === null)) {
        effective = customCaps;
    }
    if (effective === null) effective = roleDefault.slice();
    const defaultSet = new Set(roleDefault);
    const effectiveSet = new Set(effective);
    const addedRaw = pickList(['added_capabilities', 'added', 'added_permissions']);
    const removedRaw = pickList(['removed_capabilities', 'removed', 'removed_permissions']);
    const added = addedRaw || effective.filter(id => !defaultSet.has(id));
    const removed = removedRaw || roleDefault.filter(id => !effectiveSet.has(id));
    const computedCustomized = added.length > 0 || removed.length > 0;
    let customized;
    if (customizedFlag !== null && src.customized !== undefined) {
        customized = customizedFlag;
    } else if (
        'added_capabilities' in src
        || 'removed_capabilities' in src
        || 'default_capabilities' in src
        || 'role_default_capabilities' in src
    ) {
        customized = computedCustomized;
    } else {
        customized = customizedFlag === null ? computedCustomized : customizedFlag;
    }

    const presetMatch = findRoleSpec(rolePreset);
    const mcpDefaultRaw = pickList(['default_mcp_tools', 'role_default_mcp_tools', 'mcp_role_default']);
    const mcpEffectiveRaw = pickList(['effective_mcp_tools', 'mcp_tools', 'allowed_mcp_tools']);
    const allowedToolsRaw = String(src.allowed_tools ?? '').trim();
    const defaultScope = mcpDefaultRaw !== null
        ? pmMcpScopeFromTools(mcpDefaultRaw)
        : (presetMatch
            ? pmRoleMcpScopeFromRaw(presetMatch.mcp_tools, presetMatch.allowed_tools ?? presetMatch.allowed_mcp_tools)
            : { mode: 'none', selected: [] });
    const effectiveScope = mcpEffectiveRaw !== null
        ? pmMcpScopeFromTools(mcpEffectiveRaw)
        : (allowedToolsRaw
            ? pmRoleMcpScopeFromRaw([], allowedToolsRaw)
            : { mode: defaultScope.mode, selected: defaultScope.selected.slice() });
    const allMcpIds = pmMcpAllIds([defaultScope.selected, effectiveScope.selected]);
    const computedMcpDiff = pmComputeMcpDiff(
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
        : pmPermFlag(mcpCustomizedRaw, mcpAdded.length > 0 || mcpRemoved.length > 0);

    return {
        loading: false,
        error: '',
        rolePreset,
        roleDefault,
        effective,
        selected: new Set(effective),
        added,
        removed,
        customized,
        mcpDefaultMode: defaultScope.mode,
        mcpDefaultSelected: defaultScope.selected.slice(),
        mcpMode: effectiveScope.mode,
        mcpSelected: new Set(effectiveScope.selected),
        mcpEffective: mcpEffectiveRaw !== null
            ? pmUniqueStrings(mcpEffectiveRaw)
            : (effectiveScope.mode === 'all' ? ['*'] : effectiveScope.selected.slice()),
        mcpAdded,
        mcpRemoved,
        mcpCustomized,
        saving: false
    };
}

function renderPermissionsModalHtml(m) {
    const username = String(m.username || '');
    let bodyHtml = '';
    if (m.loading) {
        bodyHtml = loadingHtml();
    } else if (m.error) {
        bodyHtml = errorHtml(m.error);
    } else {
        const selected = m.selected instanceof Set ? m.selected : new Set(m.selected || []);
        const addedSet = new Set(Array.isArray(m.added) ? m.added : []);
        const removedSet = new Set(Array.isArray(m.removed) ? m.removed : []);
        const catalog = pmBuildCatalogWithExtras(state.permissionCatalog, [
            ...(m.roleDefault || []),
            ...(m.effective || []),
            ...Array.from(selected)
        ]);
        const groups = pmGroupPermissions(catalog, { includeAdminOnly: isAdminAccount() });
        const permGrid = groups.length === 0
            ? `<div class="ges-pmt-placeholder">${esc(tr('permissionsNoItems'))}</div>`
            : `<div class="ges-perm-grid">${groups.map(({ label, items }) => `
                <fieldset class="ges-perm-group">
                    <legend class="ges-perm-group-title">${esc(label)} (${esc(String(items.length))})</legend>
                    ${items.map((item) => {
                        const checked = selected.has(item.id);
                        const isAdded = addedSet.has(item.id);
                        const isRemoved = removedSet.has(item.id);
                        const lock = isCapLockedForActor(item);
                        const itemCls = `ges-perm-item${isAdded ? ' is-added' : ''}${isRemoved ? ' is-removed' : ''}${lock.locked ? ' is-locked' : ''}`;
                        const badgeText = isAdded
                            ? `+${tr('permissionsAdded')}`
                            : (isRemoved ? `-${tr('permissionsRemoved')}` : '');
                        const titleAttr = lock.locked ? ` title="${esc(lock.reason)}"` : '';
                        return `
                            <label class="${itemCls}" data-ges-pmt-perm-item="${esc(item.id)}"${titleAttr}>
                                <input type="checkbox" data-ges-pmt-perm-checkbox data-cap-id="${esc(item.id)}" ${checked ? 'checked' : ''} ${lock.locked ? 'disabled' : ''}>
                                <span class="ges-pmt-perm-text">
                                    <span>
                                        ${esc(item.label || item.id)}
                                        ${item.admin_only ? `<span class="ges-pmt-admin-tag">${esc(tr('capAdminTag'))}</span>` : ''}
                                        ${lock.locked ? `<i class="fa-solid fa-lock ges-pmt-lock-icon" aria-hidden="true"></i>` : ''}
                                    </span>
                                    <span class="ges-pmt-mono">${esc(item.id)}</span>
                                    ${item.description ? `<span class="ges-pmt-hint">${esc(item.description)}</span>` : ''}
                                    <span class="ges-pmt-pill ges-pmt-pill-info" data-ges-pmt-perm-badge="${esc(item.id)}"${badgeText ? '' : ' hidden'}>${esc(badgeText)}</span>
                                </span>
                            </label>
                        `;
                    }).join('')}
                </fieldset>
            `).join('')}</div>`;
        const addedChips = (m.added || []).map(id => `<span class="ges-pmt-pill ges-pmt-pill-ok">+${esc(String(id))}</span>`).join('');
        const removedChips = (m.removed || []).map(id => `<span class="ges-pmt-pill ges-pmt-pill-danger">-${esc(String(id))}</span>`).join('');
        const stateBadge = m.customized
            ? `<span class="ges-badge-custom">${esc(tr('permissionsCustomized'))}</span>`
            : `<span class="ges-badge-system">${esc(tr('permissionsRoleDefault'))}</span>`;

        const mcpSelected = m.mcpSelected instanceof Set ? m.mcpSelected : new Set(m.mcpSelected || []);
        const mcpCatalog = pmBuildMcpCatalogWithExtras([
            m.mcpDefaultSelected || [],
            m.mcpEffective || [],
            Array.from(mcpSelected)
        ]);
        const mcpGroups = pmMcpGroupsWithItems(mcpCatalog, state.mcpToolGroups);
        const mcpMode = m.mcpMode || 'none';
        const mcpAll = mcpMode === 'all';
        const mcpAddedSet = new Set(Array.isArray(m.mcpAdded) ? m.mcpAdded : []);
        const mcpRemovedSet = new Set(Array.isArray(m.mcpRemoved) ? m.mcpRemoved : []);
        const selectedMcpCount = mcpAll ? mcpCatalog.length : (mcpMode === 'custom' ? mcpSelected.size : 0);
        const mcpGrid = mcpGroups.length === 0
            ? `<div class="ges-pmt-placeholder">${esc(tr('mcpEmpty'))}</div>`
            : `<div class="ges-perm-grid">${mcpGroups.map(({ label, items }) => `
                <div class="ges-perm-group">
                    <div class="ges-pmt-preset-head">
                        <h4 class="ges-pmt-section-title">${esc(label)}</h4>
                        <span class="ges-pmt-count-badge">${esc(String(items.length))}</span>
                    </div>
                    ${items.map((item) => {
                        const checked = mcpAll || (mcpMode === 'custom' && mcpSelected.has(item.id));
                        const isAdded = mcpAddedSet.has(item.id);
                        const isRemoved = mcpRemovedSet.has(item.id);
                        const itemCls = `ges-perm-item ges-mcp-item${isAdded ? ' is-added' : ''}${isRemoved ? ' is-removed' : ''}`;
                        const badgeText = isAdded
                            ? `+${tr('permissionsAdded')}`
                            : (isRemoved ? `-${tr('permissionsRemoved')}` : '');
                        return `
                            <label class="${itemCls}" data-ges-pmt-mcp-item="${esc(item.id)}">
                                <input type="checkbox" data-ges-pmt-mcp-checkbox data-tool-id="${esc(item.id)}" ${checked ? 'checked' : ''}>
                                <span class="ges-pmt-perm-text">
                                    <span class="ges-mcp-item-head">
                                        <span>${esc(item.label || item.id)}</span>
                                        ${pmMcpAccessBadgeHtml(item.access)}
                                    </span>
                                    <span class="ges-pmt-mono">${esc(item.id)}</span>
                                    ${item.description ? `<span class="ges-pmt-hint">${esc(item.description)}</span>` : ''}
                                    <span class="ges-pmt-pill ges-pmt-pill-info" data-ges-pmt-mcp-badge="${esc(item.id)}"${badgeText ? '' : ' hidden'}>${esc(badgeText)}</span>
                                </span>
                            </label>
                        `;
                    }).join('')}
                </div>
            `).join('')}</div>`;
        const mcpAddedChips = (m.mcpAdded || []).map(id => `<span class="ges-pmt-pill ges-pmt-pill-ok">+${esc(String(id))}</span>`).join('');
        const mcpRemovedChips = (m.mcpRemoved || []).map(id => `<span class="ges-pmt-pill ges-pmt-pill-danger">-${esc(String(id))}</span>`).join('');
        const mcpStateBadge = m.mcpCustomized
            ? `<span class="ges-badge-custom">${esc(tr('mcpCustomized'))}</span>`
            : `<span class="ges-badge-system">${esc(tr('mcpDefault'))}</span>`;
        bodyHtml = `
            <div style="display:flex;align-items:center;gap:0.4rem;flex-wrap:wrap;">
                ${stateBadge.replace('<span ', '<span data-ges-pmt-perm-state-badge ')}
                ${m.rolePreset ? `<span class="ges-pmt-pill">${esc(tr('permissionsRole'))}: ${esc(String(m.rolePreset))}</span>` : ''}
            </div>
            <div class="ges-pmt-chip-row" data-ges-pmt-perm-diff-summary${(addedChips || removedChips) ? '' : ' hidden'}>
                ${addedChips ? `<span class="ges-pmt-hint">+${esc(tr('permissionsAdded'))}:</span> ${addedChips}` : ''}
                ${removedChips ? `<span class="ges-pmt-hint">-${esc(tr('permissionsRemoved'))}:</span> ${removedChips}` : ''}
            </div>
            <form id="ges-pmt-permissions-form" data-ges-pmt-modal-form="true" class="ges-pmt-modal-form">
                <h4 class="ges-pmt-section-title">${esc(tr('webPermissionsHeading'))}</h4>
                <p class="ges-pmt-hint" style="margin:0;">${esc(tr('permissionsHint'))}</p>
                ${permGrid}
                <div class="ges-pmt-card ges-mcp-picker">
                    <div class="ges-pmt-preset-head">
                        <div>
                            <h4 class="ges-pmt-section-title">${esc(tr('mcpHeading'))}</h4>
                            <div class="ges-pmt-hint">${esc(tr('mcpHint'))}</div>
                        </div>
                        <div style="display:flex;align-items:center;gap:0.35rem;flex-wrap:wrap;">
                            ${mcpStateBadge.replace('<span ', '<span data-ges-pmt-mcp-state-badge ')}
                            <span class="ges-pmt-count-badge" data-ges-pmt-mcp-count>${esc(String(selectedMcpCount))}</span>
                        </div>
                    </div>
                    <div class="ges-mcp-quick" style="display:flex;gap:0.35rem;flex-wrap:wrap;">
                        <button type="button" class="ges-pmt-btn ges-pmt-btn-sm" data-ges-pmt-modal-action="perm-mcp-quick" data-mcp-mode="all">
                            <i class="fa-solid fa-asterisk" aria-hidden="true"></i> ${esc(tr('mcpSelectAll'))}
                        </button>
                        <button type="button" class="ges-pmt-btn ges-pmt-btn-sm" data-ges-pmt-modal-action="perm-mcp-quick" data-mcp-mode="read">
                            <i class="fa-solid fa-eye" aria-hidden="true"></i> ${esc(tr('mcpReadOnly'))}
                        </button>
                        <button type="button" class="ges-pmt-btn ges-pmt-btn-sm" data-ges-pmt-modal-action="perm-mcp-quick" data-mcp-mode="none">
                            <i class="fa-solid fa-ban" aria-hidden="true"></i> ${esc(tr('mcpClear'))}
                        </button>
                    </div>
                    <div class="ges-pmt-chip-row" data-ges-pmt-mcp-diff-summary${(mcpAddedChips || mcpRemovedChips) ? '' : ' hidden'}>
                        ${mcpAddedChips ? `<span class="ges-pmt-hint">+${esc(tr('permissionsAdded'))}:</span> ${mcpAddedChips}` : ''}
                        ${mcpRemovedChips ? `<span class="ges-pmt-hint">-${esc(tr('permissionsRemoved'))}:</span> ${mcpRemovedChips}` : ''}
                    </div>
                    ${mcpGrid}
                </div>
                <div class="ges-pmt-form-actions">
                    <button type="button" class="ges-pmt-btn" data-ges-pmt-modal-action="close">${esc(tr('cancel'))}</button>
                    <button type="button" class="ges-pmt-btn" data-ges-pmt-modal-action="reset-permissions" ${m.saving ? 'disabled' : ''}>
                        <i class="fa-solid fa-rotate-left" aria-hidden="true"></i> ${esc(tr('permissionsReset'))}
                    </button>
                    <button type="button" class="ges-pmt-btn" data-ges-pmt-modal-action="reset-mcp" ${m.saving ? 'disabled' : ''}>
                        <i class="fa-solid fa-plug-circle-xmark" aria-hidden="true"></i> ${esc(tr('permissionsResetMcp'))}
                    </button>
                    <button type="submit" class="ges-pmt-btn ges-pmt-btn-primary" ${m.saving ? 'disabled' : ''}>
                        <i class="fa-solid fa-floppy-disk" aria-hidden="true"></i> ${esc(tr('permissionsSave'))}
                    </button>
                </div>
            </form>
        `;
    }
    return `
        <div class="ges-pmt-modal-inner">
            <div class="ges-pmt-modal-head">
                <div>
                    <h3 class="ges-pmt-modal-title">${esc(tr('permissionsTitle'))}${username ? ` — <code>${esc(username)}</code>` : ''}</h3>
                </div>
                <button type="button" class="ges-pmt-btn ges-pmt-btn-sm" data-ges-pmt-modal-action="close" aria-label="${esc(tr('close'))}">
                    <i class="fa-solid fa-xmark" aria-hidden="true"></i>
                </button>
            </div>
            <div data-ges-pmt-modal-error></div>
            ${bodyHtml}
        </div>
    `;
}

function renderModalInnerHtml(m) {
    if (m.type === 'create') return renderCreateModalHtml(m);
    if (m.type === 'edit') return renderEditModalHtml(m);
    if (m.type === 'reset') return renderResetModalHtml(m);
    if (m.type === 'offboard') return renderOffboardModalHtml(m);
    if (m.type === 'offboard-result') return renderOffboardResultModalHtml(m);
    if (m.type === 'secret') return renderSecretModalHtml(m);
    if (m.type === 'permissions') return renderPermissionsModalHtml(m);
    if (m.type === 'role-create' || m.type === 'role-edit') return renderRoleFormModalHtml(m);
    return '';
}

function openCreateModal(preset = state.selectedPreset) {
    state.selectedPreset = String(preset || 'developer');
    const scope = resolvePresetMcpScope(state.selectedPreset);
    const capsDefault = pmRolePresetCapabilities(state.selectedPreset);
    state.modal = {
        type: 'create',
        preset: state.selectedPreset,
        allowedProjects: defaultProjectValue(),
        issuePat: true,
        mcpMode: scope.mode,
        mcpSelected: new Set(
            scope.mode === 'all' ? pmVisibleMcpCatalog().map(i => i.id) : scope.selected
        ),
        mcpDirty: false,
        capsDefault,
        capsSelected: new Set(capsDefault),
        capsDirty: false,
        capsReset: false
    };
    renderModal();
}

function openEditModal(username) {
    const user = (state.users || []).find(u => String(u.username || '') === String(username || ''));
    if (!user) {
        PBWorkbench.showToast(tr('errorGeneric'), 'error');
        return;
    }
    const rolePreset = String(user.role_preset || '').trim().toLowerCase();
    const capsDefault = pmRolePresetCapabilities(rolePreset);
    const initialEffective = Array.isArray(user.effective_capabilities) && user.effective_capabilities.length > 0
        ? pmUniqueStrings(user.effective_capabilities)
        : capsDefault;
    state.modal = {
        type: 'edit',
        username: user.username,
        user,
        preset: rolePreset,
        capsDefault,
        capsSelected: new Set(initialEffective),
        capsDirty: false,
        capsReset: false
    };
    renderModal();
}

function openRoleCreateModal() {
    if (!isAdminAccount()) return;
    state.modal = {
        type: 'role-create',
        role: {
            role_id: '',
            display_name: '',
            description: '',
            base_role: 'collaborator',
            default_route: '/app/overview',
            creatable_by_pm: false,
            llm_enabled: true
        },
        capabilities: new Set(['doc:read_approved', 'copilot:ask'])
    };
    renderModal();
}

function openRoleEditModal(roleId) {
    if (!isAdminAccount()) return;
    const role = (state.presets || []).find(p => (
        String(p?.role_preset || p?.role_id || '').trim().toLowerCase() === String(roleId || '').trim().toLowerCase()
    ));
    if (!role) {
        PBWorkbench.showToast(tr('errorGeneric'), 'error');
        return;
    }
    state.modal = {
        type: 'role-edit',
        roleId: String(role.role_id || role.role_preset),
        role: { ...role },
        capabilities: new Set(pmStringList(role.capabilities))
    };
    renderModal();
}

function openResetModal(username) {
    const user = (state.users || []).find(u => String(u.username || '') === String(username || ''));
    state.modal = { type: 'reset', username: username, displayName: user?.display_name || '' };
    renderModal();
}

function openOffboardModal(username) {
    const user = (state.users || []).find(u => String(u.username || '') === String(username || ''));
    state.modal = { type: 'offboard', username: username, displayName: user?.display_name || '' };
    renderModal();
}

async function openPermissionsModal(username) {
    const name = String(username || '').trim();
    if (!name) return;
    const user = (state.users || []).find(u => String(u.username || '') === name);
    state.modal = {
        type: 'permissions',
        username: name,
        loading: true,
        error: '',
        rolePreset: user?.role_preset || '',
        roleDefault: [],
        effective: [],
        selected: new Set(),
        added: [],
        removed: [],
        customized: false,
        mcpDefaultMode: 'none',
        mcpDefaultSelected: [],
        mcpMode: 'none',
        mcpSelected: new Set(),
        mcpEffective: [],
        mcpAdded: [],
        mcpRemoved: [],
        mcpCustomized: false,
        saving: false
    };
    renderModal();
    try {
        const data = await PBWorkbench.apiJson(userPath(name, '/permissions'));
        if (!state.modal || state.modal.type !== 'permissions' || state.modal.username !== name) return;
        const normalized = pmNormalizeUserPermissionsPayload(data, name, user?.role_preset || '');
        state.modal = { ...state.modal, ...normalized, loading: false, error: '' };
        renderModal();
    } catch (err) {
        if (!state.modal || state.modal.type !== 'permissions' || state.modal.username !== name) return;
        state.modal = {
            ...state.modal,
            loading: false,
            error: err?.status === 403 ? formatForbiddenMessage(err) : (err?.message || tr('errorGeneric'))
        };
        renderModal();
    }
}

function updatePmPermItemDom(capId) {
    if (!state.modal || state.modal.type !== 'permissions') return;
    const dlg = typeof document !== 'undefined' ? document.getElementById(MODAL_ID) : null;
    if (!dlg) return;
    const selected = state.modal.selected instanceof Set
        ? state.modal.selected
        : new Set(state.modal.selected || []);
    const defaultSet = new Set(state.modal.roleDefault || []);
    state.modal.added = Array.from(selected).filter(id => !defaultSet.has(id));
    state.modal.removed = (state.modal.roleDefault || []).filter(id => !selected.has(id));
    state.modal.customized = state.modal.added.length > 0 || state.modal.removed.length > 0;
    const addedSet = new Set(state.modal.added);
    const removedSet = new Set(state.modal.removed);
    const labels = dlg.querySelectorAll('[data-ges-pmt-perm-item]');
    for (const label of labels) {
        if (label.getAttribute('data-ges-pmt-perm-item') !== capId) continue;
        const isAdded = addedSet.has(capId);
        const isRemoved = removedSet.has(capId);
        label.classList.toggle('is-added', isAdded);
        label.classList.toggle('is-removed', isRemoved);
        const badge = label.querySelector('[data-ges-pmt-perm-badge]');
        if (badge) {
            const text = isAdded
                ? `+${tr('permissionsAdded')}`
                : (isRemoved ? `-${tr('permissionsRemoved')}` : '');
            badge.textContent = text;
            if (text) badge.removeAttribute('hidden');
            else badge.setAttribute('hidden', '');
        }
        break;
    }
    const stateBadge = dlg.querySelector('[data-ges-pmt-perm-state-badge]');
    if (stateBadge) {
        stateBadge.className = state.modal.customized ? 'ges-badge-custom' : 'ges-badge-system';
        stateBadge.textContent = state.modal.customized ? tr('permissionsCustomized') : tr('permissionsRoleDefault');
    }
    const diffEl = dlg.querySelector('[data-ges-pmt-perm-diff-summary]');
    if (diffEl) {
        const addedChips = (state.modal.added || []).map(id => `<span class="ges-pmt-pill ges-pmt-pill-ok">+${esc(String(id))}</span>`).join('');
        const removedChips = (state.modal.removed || []).map(id => `<span class="ges-pmt-pill ges-pmt-pill-danger">-${esc(String(id))}</span>`).join('');
        diffEl.innerHTML = (addedChips ? `<span class="ges-pmt-hint">+${esc(tr('permissionsAdded'))}:</span> ${addedChips}` : '')
            + (removedChips ? `<span class="ges-pmt-hint">-${esc(tr('permissionsRemoved'))}:</span> ${removedChips}` : '');
        if (addedChips || removedChips) diffEl.removeAttribute('hidden');
        else diffEl.setAttribute('hidden', '');
    }
}

function updatePmMcpItemDom(toolId) {
    if (!state.modal || state.modal.type !== 'permissions') return;
    const dlg = typeof document !== 'undefined' ? document.getElementById(MODAL_ID) : null;
    if (!dlg) return;
    const m = state.modal;
    const selected = m.mcpSelected instanceof Set ? m.mcpSelected : new Set(m.mcpSelected || []);
    const allIds = pmMcpAllIds([
        m.mcpDefaultSelected || [],
        Array.from(selected),
        m.mcpEffective || []
    ]);
    const diff = pmComputeMcpDiff(
        m.mcpDefaultMode,
        m.mcpDefaultSelected,
        m.mcpMode,
        Array.from(selected),
        allIds
    );
    m.mcpAdded = diff.added;
    m.mcpRemoved = diff.removed;
    m.mcpCustomized = diff.added.length > 0 || diff.removed.length > 0;
    const addedSet = new Set(m.mcpAdded);
    const removedSet = new Set(m.mcpRemoved);
    const labels = dlg.querySelectorAll('[data-ges-pmt-mcp-item]');
    labels.forEach((label) => {
        const id = String(label.getAttribute('data-ges-pmt-mcp-item') || '');
        const isAdded = addedSet.has(id);
        const isRemoved = removedSet.has(id);
        label.classList.toggle('is-added', isAdded);
        label.classList.toggle('is-removed', isRemoved);
        const badge = label.querySelector('[data-ges-pmt-mcp-badge]');
        if (badge) {
            const text = isAdded
                ? `+${tr('permissionsAdded')}`
                : (isRemoved ? `-${tr('permissionsRemoved')}` : '');
            badge.textContent = text;
            if (text) badge.removeAttribute('hidden');
            else badge.setAttribute('hidden', '');
        }
    });
    const countEl = dlg.querySelector('[data-ges-pmt-mcp-count]');
    if (countEl) {
        const count = m.mcpMode === 'all'
            ? allIds.length
            : (m.mcpMode === 'custom' ? selected.size : 0);
        countEl.textContent = String(count);
    }
    const mcpStateBadge = dlg.querySelector('[data-ges-pmt-mcp-state-badge]');
    if (mcpStateBadge) {
        mcpStateBadge.className = m.mcpCustomized ? 'ges-badge-custom' : 'ges-badge-system';
        mcpStateBadge.textContent = m.mcpCustomized ? tr('mcpCustomized') : tr('mcpDefault');
    }
    const mcpDiffEl = dlg.querySelector('[data-ges-pmt-mcp-diff-summary]');
    if (mcpDiffEl) {
        const addedChips = (m.mcpAdded || []).map(id => `<span class="ges-pmt-pill ges-pmt-pill-ok">+${esc(String(id))}</span>`).join('');
        const removedChips = (m.mcpRemoved || []).map(id => `<span class="ges-pmt-pill ges-pmt-pill-danger">-${esc(String(id))}</span>`).join('');
        mcpDiffEl.innerHTML = (addedChips ? `<span class="ges-pmt-hint">+${esc(tr('permissionsAdded'))}:</span> ${addedChips}` : '')
            + (removedChips ? `<span class="ges-pmt-hint">-${esc(tr('permissionsRemoved'))}:</span> ${removedChips}` : '');
        if (addedChips || removedChips) mcpDiffEl.removeAttribute('hidden');
        else mcpDiffEl.setAttribute('hidden', '');
    }
    void toolId;
}

// =========================================================================
// Modal Submissions
// =========================================================================

const USERNAME_FROM_DOM = (id) => {
    const el = document.getElementById(id);
    return el ? String(el.value || '').trim() : '';
};

function readQuotaPayload(payload, idPrefix) {
    const fields = [
        ['rpm_limit', 'rpm'],
        ['tpm_limit', 'tpm'],
        ['daily_token_limit', 'daily'],
        ['max_concurrent_requests', 'concurrent'],
        ['max_queued_requests', 'max-queued'],
        ['min_request_interval_ms', 'min-interval']
    ];
    for (const [fieldName, suffix] of fields) {
        const el = document.getElementById(`${idPrefix}-${suffix}`);
        const parsed = readOptionalNonNegativeInt(el ? el.value : '');
        if (!parsed.ok) return false;
        if (parsed.value !== undefined) payload[fieldName] = parsed.value;
    }
    return true;
}

async function handleModalSubmit() {
    const m = state.modal;
    if (!m) return;
    clearModalError();
    if (m.type === 'create') {
        await submitCreateUser();
    } else if (m.type === 'edit') {
        await submitEditUser();
    } else if (m.type === 'reset') {
        await submitResetPassword();
    } else if (m.type === 'offboard') {
        await submitOffboard();
    } else if (m.type === 'permissions') {
        await submitPermissions();
    } else if (m.type === 'role-create' || m.type === 'role-edit') {
        await submitRoleForm();
    }
}

async function submitRoleForm() {
    const m = state.modal;
    if (!m || !isAdminAccount()) return;
    const isEdit = m.type === 'role-edit';
    const roleId = isEdit
        ? String(m.roleId || '').trim().toLowerCase()
        : USERNAME_FROM_DOM('ges-pmt-role-id').toLowerCase();
    const displayName = USERNAME_FROM_DOM('ges-pmt-role-display-name');
    const description = USERNAME_FROM_DOM('ges-pmt-role-description');
    const baseRoleEl = document.getElementById('ges-pmt-role-base');
    const defaultRoute = USERNAME_FROM_DOM('ges-pmt-role-default-route') || '/app/overview';
    const pmCreatable = Boolean(document.getElementById('ges-pmt-role-pm-creatable')?.checked);
    const llmEnabled = Boolean(document.getElementById('ges-pmt-role-llm-enabled')?.checked);
    const capabilities = pmUniqueStrings(Array.from(m.capabilities || []));

    if (!isEdit && !/^[a-z][a-z0-9_-]{1,31}$/.test(roleId)) {
        setModalError(tr('roleIdRequired'));
        return;
    }
    if (!displayName) {
        setModalError(tr('roleDisplayNameRequired'));
        return;
    }
    const payload = {
        display_name: displayName,
        description,
        base_role: baseRoleEl ? String(baseRoleEl.value || 'collaborator') : 'collaborator',
        default_route: defaultRoute,
        creatable_by_pm: pmCreatable,
        llm_enabled: llmEnabled,
        capabilities
    };
    if (!isEdit) payload.role_id = roleId;
    try {
        await PBWorkbench.apiJson(
            isEdit ? `/admin/gateway/roles/${encodeURIComponent(roleId)}` : '/admin/gateway/roles',
            {
                method: isEdit ? 'PATCH' : 'POST',
                headers: JSON_HEADERS,
                body: JSON.stringify(payload)
            }
        );
        PBWorkbench.showToast(tr('roleSaved'), 'success', 3000);
        await Promise.allSettled([loadPresets(), loadUsers()]);
        closeModal();
    } catch (err) {
        const msg = err?.status === 403 ? formatForbiddenMessage(err) : (err?.message || tr('errorGeneric'));
        setModalError(msg);
        PBWorkbench.showToast(msg, err?.status === 403 ? 'warning' : 'error');
    }
}

async function deleteRolePreset(roleId) {
    if (!isAdminAccount()) return;
    const cleanId = String(roleId || '').trim().toLowerCase();
    if (!cleanId) return;
    if (typeof window !== 'undefined' && typeof window.confirm === 'function') {
        if (!window.confirm(tr('roleDeleteConfirm', { id: cleanId }))) return;
    }
    try {
        await PBWorkbench.apiJson(`/admin/gateway/roles/${encodeURIComponent(cleanId)}`, { method: 'DELETE' });
        PBWorkbench.showToast(tr('roleDeleted'), 'success', 3000);
        await Promise.allSettled([loadPresets(), loadUsers()]);
    } catch (err) {
        PBWorkbench.showToast(err?.message || tr('errorGeneric'), 'error');
    }
}

async function resetDefaultRolePresets() {
    if (!isAdminAccount()) return;
    if (typeof window !== 'undefined' && typeof window.confirm === 'function') {
        if (!window.confirm(tr('roleResetConfirm'))) return;
    }
    try {
        await PBWorkbench.apiJson('/admin/gateway/roles/reset-defaults', { method: 'POST' });
        PBWorkbench.showToast(tr('roleResetDone'), 'success', 3000);
        await Promise.allSettled([loadPresets(), loadUsers()]);
    } catch (err) {
        PBWorkbench.showToast(err?.message || tr('errorGeneric'), 'error');
    }
}

async function submitCreateUser() {
    const m = state.modal;
    const username = USERNAME_FROM_DOM('ges-pmt-create-username');
    const passwordEl = document.getElementById('ges-pmt-create-password');
    const password = passwordEl ? String(passwordEl.value || '') : '';
    const parsedIdentity = parseNameOrEmail(
        USERNAME_FROM_DOM('ges-pmt-create-name-email'),
        USERNAME_FROM_DOM('ges-pmt-create-email')
    );
    const displayName = parsedIdentity.displayName;
    const email = parsedIdentity.email;
    const presetEl = document.getElementById('ges-pmt-create-preset');
    const rolePreset = presetEl ? String(presetEl.value || '') : '';
    const projectsRaw = USERNAME_FROM_DOM('ges-pmt-create-projects');
    const projects = parseList(projectsRaw);
    const modelsRaw = USERNAME_FROM_DOM('ges-pmt-create-models');
    const issuePatEl = document.getElementById('ges-pmt-create-issue-pat');
    const issuePat = Boolean(issuePatEl?.checked);
    const ttlRaw = USERNAME_FROM_DOM('ges-pmt-create-pat-ttl');

    if (!username) {
        setModalError(tr('validationUsernameRequired'));
        return;
    }
    if (password.length < 8) {
        setModalError(tr('validationPasswordMin'));
        return;
    }
    if (projects.length === 0) {
        const adv = document.getElementById('ges-pmt-create-advanced');
        if (adv) adv.open = true;
        const projEl = document.getElementById('ges-pmt-create-projects');
        if (projEl) projEl.focus();
        setModalError(tr('validationProjectsRequired'));
        return;
    }

    const payload = {
        username,
        password,
        display_name: displayName,
        email: email || null,
        role_preset: rolePreset,
        allowed_projects: projects,
        issue_pat: issuePat
    };
    if (m && m.type === 'create' && m.mcpDirty) {
        const mcpSelected = m.mcpSelected instanceof Set ? Array.from(m.mcpSelected) : [];
        payload.mcp_tools = pmMcpPayloadList(m.mcpMode, mcpSelected);
    }
    if (m && m.type === 'create' && m.capsDirty) {
        const capsSelected = m.capsSelected instanceof Set ? Array.from(m.capsSelected) : [];
        payload.custom_capabilities = pmUniqueStrings(capsSelected);
    }
    if (!readQuotaPayload(payload, 'ges-pmt-create')) {
        const adv = document.getElementById('ges-pmt-create-advanced');
        if (adv) adv.open = true;
        setModalError(tr('validationNumber'));
        return;
    }
    const models = parseList(modelsRaw);
    if (models.length > 0) payload.allowed_models = models;
    if (issuePat && ttlRaw) {
        const parsedTtl = readOptionalNonNegativeInt(ttlRaw);
        if (!parsedTtl.ok || !parsedTtl.value || parsedTtl.value < 1) {
            const adv = document.getElementById('ges-pmt-create-advanced');
            if (adv) adv.open = true;
            setModalError(tr('validationTtl'));
            return;
        }
        payload.pat_ttl_days = parsedTtl.value;
    }

    try {
        const res = await PBWorkbench.apiJson('/pm/team/users', {
            method: 'POST',
            headers: JSON_HEADERS,
            body: JSON.stringify(payload)
        });
        const secret = String(res?.api_key || res?.gateway_key || res?.token || '').trim();
        PBWorkbench.showToast(`${tr('createSubmit')}: ${username}`, 'success', 3200);
        await loadUsers();
        if (secret) {
            const primaryProj = projects.find(p => p && p !== '*' && p !== '__none__') || projects[0] || defaultProjectValue() || 'default';
            state.modal = {
                type: 'secret',
                username,
                tempPassword: password,
                rolePreset,
                projectId: primaryProj,
                secret,
                key: res?.key || null
            };
            renderModal();
        } else {
            closeModal();
        }
    } catch (err) {
        if (err?.status === 403) {
            const msg = formatForbiddenMessage(err);
            setModalError(msg);
            PBWorkbench.showToast(msg, 'warning');
        } else {
            setModalError(err?.message || tr('errorGeneric'));
            PBWorkbench.showToast(err?.message || tr('errorGeneric'), 'error');
        }
    }
}

async function submitEditUser() {
    const m = state.modal;
    if (!m || !m.username) return;
    const username = m.username;
    const displayName = USERNAME_FROM_DOM('ges-pmt-edit-display-name');
    const email = USERNAME_FROM_DOM('ges-pmt-edit-email');
    const presetEl = document.getElementById('ges-pmt-edit-preset');
    const rolePreset = presetEl ? String(presetEl.value || '') : '';
    const projects = parseList(USERNAME_FROM_DOM('ges-pmt-edit-projects'));
    if (projects.length === 0) {
        setModalError(tr('validationProjectsRequired'));
        return;
    }

    const payload = {
        display_name: displayName,
        email: email || null,
        role_preset: rolePreset,
        allowed_projects: projects
    };
    if (m.capsReset) {
        payload.reset_capabilities_to_role = true;
    } else if (m.capsDirty) {
        const capsSelected = m.capsSelected instanceof Set ? Array.from(m.capsSelected) : [];
        payload.custom_capabilities = pmUniqueStrings(capsSelected);
    }
    if (!readQuotaPayload(payload, 'ges-pmt-edit')) {
        setModalError(tr('validationNumber'));
        return;
    }
    const models = parseList(USERNAME_FROM_DOM('ges-pmt-edit-models'));
    if (models.length > 0) payload.allowed_models = models;

    try {
        await PBWorkbench.apiJson(userPath(username), {
            method: 'PATCH',
            headers: JSON_HEADERS,
            body: JSON.stringify(payload)
        });
        PBWorkbench.showToast(`${tr('editSubmit')}: ${username}`, 'success', 3000);
        await loadUsers();
        closeModal();
    } catch (err) {
        if (err?.status === 403) {
            const msg = formatForbiddenMessage(err);
            setModalError(msg);
            PBWorkbench.showToast(msg, 'warning');
        } else {
            setModalError(err?.message || tr('errorGeneric'));
            PBWorkbench.showToast(err?.message || tr('errorGeneric'), 'error');
        }
    }
}

async function submitPermissions() {
    const m = state.modal;
    if (!m || m.type !== 'permissions' || !m.username) return;
    if (m.saving) return;
    clearModalError();
    const username = String(m.username);
    const selected = m.selected instanceof Set ? m.selected : new Set(m.selected || []);
    const mcpSelected = m.mcpSelected instanceof Set ? m.mcpSelected : new Set(m.mcpSelected || []);
    const payload = {
        custom_capabilities: pmUniqueStrings(Array.from(selected)),
        mcp_tools: pmMcpPayloadList(m.mcpMode, Array.from(mcpSelected)),
        reset_mcp_tools_to_role: false
    };
    m.saving = true;
    try {
        await PBWorkbench.apiJson(userPath(username), {
            method: 'PATCH',
            headers: JSON_HEADERS,
            body: JSON.stringify(payload)
        });
        PBWorkbench.showToast(tr('permissionsSaved'), 'success', 3000);
        await loadUsers();
        closeModal();
    } catch (err) {
        if (state.modal) state.modal.saving = false;
        if (err?.status === 403) {
            const msg = formatForbiddenMessage(err);
            setModalError(msg);
            PBWorkbench.showToast(msg, 'warning');
        } else {
            const msg = err?.message || tr('errorGeneric');
            setModalError(msg);
            PBWorkbench.showToast(msg, 'error');
        }
    }
}

async function submitResetPermissions() {
    const m = state.modal;
    if (!m || m.type !== 'permissions' || !m.username) return;
    if (m.saving) return;
    clearModalError();
    const username = String(m.username);
    m.saving = true;
    try {
        await PBWorkbench.apiJson(userPath(username), {
            method: 'PATCH',
            headers: JSON_HEADERS,
            body: JSON.stringify({ reset_capabilities_to_role: true })
        });
        PBWorkbench.showToast(tr('permissionsResetDone'), 'success', 3000);
        await loadUsers();
        closeModal();
    } catch (err) {
        if (state.modal) state.modal.saving = false;
        if (err?.status === 403) {
            const msg = formatForbiddenMessage(err);
            setModalError(msg);
            PBWorkbench.showToast(msg, 'warning');
        } else {
            const msg = err?.message || tr('errorGeneric');
            setModalError(msg);
            PBWorkbench.showToast(msg, 'error');
        }
    }
}

async function submitResetMcpPermissions() {
    const m = state.modal;
    if (!m || m.type !== 'permissions' || !m.username) return;
    if (m.saving) return;
    clearModalError();
    const username = String(m.username);
    m.saving = true;
    try {
        await PBWorkbench.apiJson(userPath(username), {
            method: 'PATCH',
            headers: JSON_HEADERS,
            body: JSON.stringify({ reset_mcp_tools_to_role: true })
        });
        PBWorkbench.showToast(tr('permissionsResetMcpDone'), 'success', 3000);
        await loadUsers();
        closeModal();
    } catch (err) {
        if (state.modal) state.modal.saving = false;
        if (err?.status === 403) {
            const msg = formatForbiddenMessage(err);
            setModalError(msg);
            PBWorkbench.showToast(msg, 'warning');
        } else {
            const msg = err?.message || tr('errorGeneric');
            setModalError(msg);
            PBWorkbench.showToast(msg, 'error');
        }
    }
}

async function submitResetPassword() {
    const m = state.modal;
    if (!m || !m.username) return;
    const passwordEl = document.getElementById('ges-pmt-reset-password');
    const confirmEl = document.getElementById('ges-pmt-reset-confirm');
    const revokeEl = document.getElementById('ges-pmt-reset-revoke');
    const newPassword = passwordEl ? String(passwordEl.value || '') : '';
    const confirmPassword = confirmEl ? String(confirmEl.value || '') : '';
    if (newPassword.length < 8) {
        setModalError(tr('validationPasswordMin'));
        return;
    }
    if (newPassword !== confirmPassword) {
        setModalError(tr('validationPasswordMatch'));
        return;
    }
    const revokeSessions = Boolean(revokeEl?.checked);
    try {
        const res = await PBWorkbench.apiJson(userPath(m.username, '/reset-password'), {
            method: 'POST',
            headers: JSON_HEADERS,
            body: JSON.stringify({
                new_password: newPassword,
                revoke_sessions: revokeSessions
            })
        });
        PBWorkbench.showToast(
            `${tr('resetTitle')}: ${m.username} · ${tr('revokeSessionsCount')}: ${formatNumber(res?.sessions_revoked)}`,
            'success',
            3600
        );
        closeModal();
    } catch (err) {
        if (err?.status === 403) {
            const msg = formatForbiddenMessage(err);
            setModalError(msg);
            PBWorkbench.showToast(msg, 'warning');
        } else {
            setModalError(err?.message || tr('errorGeneric'));
            PBWorkbench.showToast(err?.message || tr('errorGeneric'), 'error');
        }
    }
}

async function submitOffboard() {
    const m = state.modal;
    if (!m || !m.username) return;
    const reasonEl = document.getElementById('ges-pmt-offboard-reason');
    const reason = reasonEl ? String(reasonEl.value || '').trim() : '';
    try {
        const res = await PBWorkbench.apiJson(userPath(m.username, '/offboard'), {
            method: 'POST',
            headers: JSON_HEADERS,
            body: JSON.stringify({ reason })
        });
        PBWorkbench.showToast(tr('offboardSuccess'), 'success', 3600);
        await loadUsers();
        state.modal = {
            type: 'offboard-result',
            username: m.username,
            counts: res || {}
        };
        renderModal();
    } catch (err) {
        if (err?.status === 403) {
            const msg = formatForbiddenMessage(err);
            setModalError(msg);
            PBWorkbench.showToast(msg, 'warning');
        } else {
            setModalError(err?.message || tr('errorGeneric'));
            PBWorkbench.showToast(err?.message || tr('errorGeneric'), 'error');
        }
    }
}

async function toggleUserStatus(username, targetStatus) {
    if (!username || !targetStatus) return;
    try {
        const res = await PBWorkbench.apiJson(userPath(username, '/status'), {
            method: 'PATCH',
            headers: JSON_HEADERS,
            body: JSON.stringify({ status: targetStatus })
        });
        PBWorkbench.showToast(
            `${username} → ${targetStatus === 'suspended' ? tr('statusSuspended') : tr('statusActive')}` +
            ` · ${tr('revokeSessionsCount')}: ${formatNumber(res?.sessions_revoked)}`,
            'success',
            3200
        );
        await loadUsers();
    } catch (err) {
        if (err?.status === 403) {
            PBWorkbench.showToast(formatForbiddenMessage(err), 'warning');
        } else {
            PBWorkbench.showToast(err?.message || tr('errorGeneric'), 'error');
        }
    }
}

function fallbackCopySecretText(text) {
    if (typeof document === 'undefined') return false;
    const host = document.querySelector('dialog[open]') || document.body;
    if (!host) return false;
    const previousFocus = document.activeElement;
    const field = document.createElement('textarea');
    field.value = text;
    field.setAttribute('readonly', '');
    field.style.cssText = 'position:fixed;top:0;left:-9999px;opacity:0;';
    host.appendChild(field);
    let ok = false;
    try {
        field.focus({ preventScroll: true });
        field.select();
        field.setSelectionRange(0, text.length);
        ok = document.execCommand('copy');
    } catch (_) {
        ok = false;
    } finally {
        field.remove();
        if (previousFocus && typeof previousFocus.focus === 'function' && previousFocus.isConnected) {
            try { previousFocus.focus({ preventScroll: true }); } catch (_) {}
        }
    }
    return Boolean(ok);
}

async function copySecret(secret) {
    if (!secret) return;
    const text = String(secret);
    let ok = false;
    try {
        if (typeof window !== 'undefined' && window.PBWorkbench && typeof window.PBWorkbench.copyText === 'function') {
            ok = await window.PBWorkbench.copyText(text);
        }
    } catch (_) {
        ok = false;
    }
    if (!ok) {
        ok = fallbackCopySecretText(text);
    }
    if (ok) {
        PBWorkbench.showToast(tr('copied'), 'success', 2400);
    } else {
        PBWorkbench.showToast(tr('copyFailed'), 'warning', 4200);
    }
}

// =========================================================================
// Scoped Key Provisioning Drawer
// =========================================================================

function getKeysDrawer() {
    let dlg = document.getElementById(KEYS_DRAWER_ID);
    if (!dlg) {
        dlg = document.createElement('dialog');
        dlg.id = KEYS_DRAWER_ID;
        dlg.className = 'ges-pmt-drawer-dialog';
        document.body.appendChild(dlg);
        bindKeysDrawer(dlg);
    }
    return dlg;
}

function bindKeysDrawer(dlg) {
    if (dlg.dataset.gesPmtBound === 'true') return;
    dlg.dataset.gesPmtBound = 'true';

    dlg.addEventListener('click', async (e) => {
        const btn = e.target?.closest?.('[data-ges-pmt-drawer-action]');
        if (!btn) return;
        const action = btn.getAttribute('data-ges-pmt-drawer-action');
        if (action === 'close') {
            closeKeysDrawer();
        } else if (action === 'copy-issued-key') {
            await copySecret(state.keys.issued?.api_key);
        } else if (action === 'dismiss-issued') {
            state.keys.issued = null;
            renderKeysDrawer();
        } else if (action === 'revoke-key') {
            const keyId = btn.getAttribute('data-key-id') || '';
            if (keyId) await revokeKey(keyId);
        }
    });

    dlg.addEventListener('change', (e) => {
        syncKeysFormFromField(e.target);
    });
    dlg.addEventListener('input', (e) => {
        syncKeysFormFromField(e.target);
    });

    dlg.addEventListener('submit', async (e) => {
        if (e.target?.id !== 'ges-pmt-issue-key-form') return;
        e.preventDefault();
        await submitIssueKey();
    });

    dlg.addEventListener('close', () => {
        if (!state.keys.open) return;
        state.keys.open = false;
        state.keys.issued = null;
        dlg.innerHTML = '';
    });
}

function syncKeysFormFromField(target) {
    if (!target || !target.id) return;
    if (target.id === 'ges-pmt-key-type') state.keys.form.key_type = String(target.value || 'pat');
    else if (target.id === 'ges-pmt-key-project') state.keys.form.project_id = String(target.value || '');
    else if (target.id === 'ges-pmt-key-ttl') state.keys.form.ttl_days = String(target.value || '');
    else if (target.id === 'ges-pmt-key-name') state.keys.form.name = String(target.value || '');
}

function renderKeyRowHtml(keyRow, kind) {
    const isGateway = kind === 'gw';
    const status = keyStatusInfo(keyRow);
    const statusLabel = status.revoked ? tr('keyRevoked') : (status.expired ? tr('keyExpired') : tr('keyActive'));
    const statusCls = status.revoked ? 'ges-pmt-pill-danger' : (status.expired ? 'ges-pmt-pill-warn' : 'ges-pmt-pill-ok');
    const metaName = isGateway
        ? (keyRow.key_alias || tr('notSet'))
        : (keyRow.name || tr('notSet'));
    const projectText = isGateway
        ? formatProjectValue(keyRow.project_id)
        : formatProjectValue(keyRow.allowed_projects);
    const keyId = String(keyRow.key_id || '');
    const revokeBtn = status.active
        ? `<button type="button" class="ges-pmt-btn ges-pmt-btn-sm ges-pmt-btn-danger"
                data-ges-pmt-drawer-action="revoke-key" data-key-id="${esc(keyId)}"
                ${state.keys.revokingKeyId === keyId ? 'disabled' : ''}>
                <i class="fa-solid fa-ban" aria-hidden="true"></i> ${esc(tr('revokeKey'))}
            </button>`
        : '';
    return `
        <tr class="${status.active ? '' : 'is-muted'}">
            <td>
                <div class="ges-pmt-mono">${esc(keyRow.key_prefix || tr('notSet'))}</div>
                <div class="ges-pmt-hint">${esc(isGateway ? tr('keyAlias') : tr('keyNameLabel'))}: ${esc(metaName)}</div>
            </td>
            <td><span class="ges-pmt-pill ${isGateway ? 'ges-pmt-pill-info' : ''}">${esc(isGateway ? tr('keyTypeGw') : tr('keyTypePat'))}</span></td>
            <td class="ges-pmt-mono">${esc(projectText)}</td>
            <td class="ges-pmt-mono">${esc(formatTs(keyRow.created_at))}</td>
            <td class="ges-pmt-mono">${esc(keyRow.expires_at ? formatTs(keyRow.expires_at) : tr('never'))}</td>
            <td class="ges-pmt-mono">${esc(keyRow.last_used_at ? formatTs(keyRow.last_used_at) : tr('never'))}</td>
            <td><span class="ges-pmt-pill ${statusCls}">${esc(statusLabel)}</span></td>
            <td>${revokeBtn}</td>
        </tr>
    `;
}

function renderKeysDrawer() {
    const dlg = getKeysDrawer();
    if (!state.keys.open) {
        dlg.innerHTML = '';
        if (dlg.open) dlg.close();
        return;
    }
    const k = state.keys;
    const form = k.form || {};
    const issued = k.issued;
    const allRows = [
        ...(Array.isArray(k.gateway_keys) ? k.gateway_keys.map(row => renderKeyRowHtml(row, 'gw')) : []),
        ...(Array.isArray(k.api_keys) ? k.api_keys.map(row => renderKeyRowHtml(row, 'pat')) : [])
    ];
    const issuedHtml = issued && issued.api_key
        ? `
            <div class="ges-pmt-secret-box">
                <div class="ges-pmt-alert-warn">
                    <i class="fa-solid fa-triangle-exclamation" aria-hidden="true"></i> ${esc(tr('copyOnceWarning'))}
                </div>
                <code id="ges-pmt-issued-key-value" class="ges-pmt-secret-code">${esc(issued.api_key)}</code>
                <div style="display:flex;justify-content:flex-end;gap:0.4rem;flex-wrap:wrap;">
                    <button type="button" class="ges-pmt-btn ges-pmt-btn-sm" data-ges-pmt-drawer-action="dismiss-issued">
                        ${esc(tr('keyDismiss'))}
                    </button>
                    <button type="button" class="ges-pmt-btn ges-pmt-btn-primary ges-pmt-btn-sm" data-ges-pmt-drawer-action="copy-issued-key">
                        <i class="fa-solid fa-copy" aria-hidden="true"></i> ${esc(tr('copyKey'))}
                    </button>
                </div>
            </div>
        `
        : '';
    const listHtml = k.loading
        ? loadingHtml()
        : (allRows.length === 0
            ? `<div class="ges-pmt-placeholder">${esc(tr('noKeys'))}</div>`
            : `
                <div class="ges-pmt-table-wrap">
                    <table class="ges-pmt-table">
                        <thead>
                            <tr>
                                <th>${esc(tr('keyPrefix'))}</th>
                                <th>${esc(tr('keyTypeCol'))}</th>
                                <th>${esc(tr('keyProject'))}</th>
                                <th>${esc(tr('keyCreated'))}</th>
                                <th>${esc(tr('keyExpires'))}</th>
                                <th>${esc(tr('keyLastUsed'))}</th>
                                <th>${esc(tr('keyStatus'))}</th>
                                <th>${esc(tr('colActions'))}</th>
                            </tr>
                        </thead>
                        <tbody>${allRows.join('')}</tbody>
                    </table>
                </div>
            `);

    dlg.innerHTML = `
        <div class="ges-pmt-drawer-inner">
            <div class="ges-pmt-modal-head">
                <div>
                    <h3 class="ges-pmt-modal-title">
                        <i class="fa-solid fa-lock" aria-hidden="true" style="color:var(--brand);"></i>
                        ${esc(tr('keysTitle'))} — <code>${esc(k.username)}</code>
                    </h3>
                    <p class="ges-pmt-hint" style="margin:0.2rem 0 0 0;">${esc(tr('prefixOnlyNote'))}</p>
                </div>
                <button type="button" class="ges-pmt-btn ges-pmt-btn-sm" data-ges-pmt-drawer-action="close" aria-label="${esc(tr('close'))}">
                    <i class="fa-solid fa-xmark" aria-hidden="true"></i>
                </button>
            </div>
            ${issuedHtml}
            <div class="ges-pmt-card">
                <h4 class="ges-pmt-section-title">${esc(tr('issueKey'))}</h4>
                ${errorHtml(k.error)}
                <form id="ges-pmt-issue-key-form" class="ges-pmt-modal-form" autocomplete="off">
                    <div class="ges-pmt-form-grid">
                        <div class="ges-pmt-field">
                            <label for="ges-pmt-key-type">${esc(tr('keyType'))}</label>
                            <select id="ges-pmt-key-type" class="ges-pmt-select">
                                <option value="pat" ${form.key_type === 'pat' ? 'selected' : ''}>${esc(tr('keyTypePat'))}</option>
                                <option value="gw" ${form.key_type === 'gw' ? 'selected' : ''}>${esc(tr('keyTypeGw'))}</option>
                            </select>
                        </div>
                        <div class="ges-pmt-field">
                            <label for="ges-pmt-key-project">${esc(tr('projectId'))}</label>
                            <input id="ges-pmt-key-project" class="ges-pmt-input" type="text" value="${esc(form.project_id || '')}" autocomplete="off" />
                        </div>
                        <div class="ges-pmt-field">
                            <label for="ges-pmt-key-ttl">${esc(tr('ttlDays'))}</label>
                            <input id="ges-pmt-key-ttl" class="ges-pmt-input" type="number" min="1" step="1" value="${esc(form.ttl_days || '')}" />
                        </div>
                        <div class="ges-pmt-field">
                            <label for="ges-pmt-key-name">${esc(tr('keyName'))}</label>
                            <input id="ges-pmt-key-name" class="ges-pmt-input" type="text" value="${esc(form.name || tr('defaultKeyName'))}" autocomplete="off" />
                        </div>
                    </div>
                    <div class="ges-pmt-form-actions">
                        <button type="submit" class="ges-pmt-btn ges-pmt-btn-primary ges-pmt-btn-sm" ${k.issuing ? 'disabled' : ''}>
                            <i class="fa-solid ${k.issuing ? 'fa-spinner fa-spin' : 'fa-plus'}" aria-hidden="true"></i> ${esc(tr('issueKey'))}
                        </button>
                    </div>
                </form>
            </div>
            <div class="ges-pmt-card">
                <h4 class="ges-pmt-section-title">${esc(tr('keysList'))}</h4>
                ${listHtml}
            </div>
        </div>
    `;
    if (!dlg.open) {
        dlg.showModal();
    }
}

function closeKeysDrawer() {
    const dlg = typeof document !== 'undefined' ? document.getElementById(KEYS_DRAWER_ID) : null;
    state.keys.open = false;
    state.keys.username = '';
    state.keys.issued = null;
    state.keys.error = '';
    if (dlg) {
        if (dlg.open) dlg.close();
        dlg.innerHTML = '';
    }
}

async function openKeysDrawer(username) {
    const user = (state.users || []).find(u => String(u.username || '') === String(username || ''));
    const projectDefault = String(user?.primary_project_id || '').trim()
        || (Array.isArray(user?.allowed_projects)
            ? String(user.allowed_projects.find(p => p && p !== '*' && p !== '__none__') || '')
            : '')
        || defaultProjectValue();
    state.keys = {
        open: true,
        username,
        gateway_keys: [],
        api_keys: [],
        loading: true,
        error: '',
        issuing: false,
        revokingKeyId: '',
        issued: null,
        form: {
            key_type: 'pat',
            project_id: projectDefault,
            ttl_days: '',
            name: 'pm-issued'
        }
    };
    getKeysDrawer();
    renderKeysDrawer();
    await loadKeys(username);
}

async function submitIssueKey() {
    const username = state.keys.username;
    if (!username || !state.keys.open || state.keys.issuing) return;
    state.keys.error = '';
    const typeEl = document.getElementById('ges-pmt-key-type');
    const projectEl = document.getElementById('ges-pmt-key-project');
    const ttlEl = document.getElementById('ges-pmt-key-ttl');
    const nameEl = document.getElementById('ges-pmt-key-name');
    const keyType = typeEl ? String(typeEl.value || 'pat') : 'pat';
    const projectId = projectEl ? String(projectEl.value || '').trim() : '';
    const ttlRaw = ttlEl ? String(ttlEl.value || '').trim() : '';
    const name = nameEl ? String(nameEl.value || '').trim() : 'pm-issued';

    state.keys.form = {
        key_type: keyType,
        project_id: projectId,
        ttl_days: ttlRaw,
        name: name || 'pm-issued'
    };

    const payload = {
        key_type: keyType,
        name: name || 'pm-issued'
    };
    if (projectId) payload.project_id = projectId;
    if (ttlRaw) {
        const parsed = readOptionalNonNegativeInt(ttlRaw);
        if (!parsed.ok || !parsed.value || parsed.value < 1) {
            state.keys.error = tr('validationTtl');
            renderKeysDrawer();
            return;
        }
        payload.ttl_days = parsed.value;
    }

    state.keys.issuing = true;
    renderKeysDrawer();
    try {
        const data = await PBWorkbench.apiJson(userPath(username, '/keys'), {
            method: 'POST',
            headers: JSON_HEADERS,
            body: JSON.stringify(payload)
        });
        state.keys.issued = {
            api_key: data?.api_key ? String(data.api_key) : '',
            key_type: data?.key_type || keyType,
            key: data?.key || null
        };
        PBWorkbench.showToast(tr('keysTitle'), 'success', 2800);
        await loadKeys(username);
    } catch (err) {
        if (err?.status === 403) {
            const msg = formatForbiddenMessage(err);
            state.keys.error = msg;
            PBWorkbench.showToast(msg, 'warning');
        } else {
            state.keys.error = err?.message || tr('errorGeneric');
            PBWorkbench.showToast(err?.message || tr('errorGeneric'), 'error');
        }
    } finally {
        state.keys.issuing = false;
        if (state.keys.open) renderKeysDrawer();
    }
}

async function revokeKey(keyId) {
    const username = state.keys.username;
    if (!username || !keyId || state.keys.revokingKeyId) return;
    state.keys.error = '';
    state.keys.revokingKeyId = keyId;
    renderKeysDrawer();
    try {
        await PBWorkbench.apiJson(userPath(username, `/keys/${encodeURIComponent(keyId)}`), {
            method: 'DELETE'
        });
        PBWorkbench.showToast(`${tr('revokeKey')}: ${keyId}`, 'success', 2800);
        await loadKeys(username);
    } catch (err) {
        if (err?.status === 403) {
            const msg = formatForbiddenMessage(err);
            state.keys.error = msg;
            PBWorkbench.showToast(msg, 'warning');
        } else {
            state.keys.error = err?.message || tr('errorGeneric');
            PBWorkbench.showToast(err?.message || tr('errorGeneric'), 'error');
        }
    } finally {
        state.keys.revokingKeyId = '';
        if (state.keys.open) renderKeysDrawer();
    }
}

// =========================================================================
// Event Binding & Lifecycle
// =========================================================================

function bindEvents(container) {
    if (!container || container.dataset.gesPmtBound === 'true') return;
    container.dataset.gesPmtBound = 'true';

    container.addEventListener('change', (e) => {
        if (e.target.matches?.('[data-ges-pmt-mem-role-select]')) {
            const uname = e.target.getAttribute('data-username') || '';
            const nextRole = String(e.target.value || 'kb_reader').trim().toLowerCase();
            if (uname) {
                void saveProjectMembership(uname, nextRole);
            }
            return;
        }
        if (e.target.matches?.('[data-ges-pmt-live-refresh]')) {
            const ms = Number(e.target.value) || 0;
            state.live.refreshMs = [0, 2000, 5000].includes(ms) ? ms : 0;
            syncLiveRefreshTimer();
            return;
        }
        const filterKey = e.target.getAttribute?.('data-ges-pmt-filter');
        if (filterKey) {
            state.filters[filterKey] = String(e.target.value || '');
            renderMain();
        }
    });

    container.addEventListener('submit', async (e) => {
        if (e.target.id === 'ges-pmt-presets-form') {
            e.preventDefault();
            const input = container.querySelector('#ges-pmt-presets-project');
            state.presetsProjectId = input ? String(input.value || '').trim() : '';
            await loadPresets();
        } else if (e.target.id === 'ges-pmt-directory-filter-form') {
            e.preventDefault();
            const projectInput = container.querySelector('#ges-pmt-filter-project');
            const statusSelect = container.querySelector('#ges-pmt-filter-status');
            const presetSelect = container.querySelector('#ges-pmt-filter-preset');
            state.filters.projectId = projectInput ? String(projectInput.value || '').trim() : state.filters.projectId;
            state.filters.status = statusSelect ? String(statusSelect.value || '') : state.filters.status;
            state.filters.preset = presetSelect ? String(presetSelect.value || '') : state.filters.preset;
            await loadUsers();
        } else if (e.target.id === 'ges-pmt-usage-audit-form') {
            e.preventDefault();
            readUsageAuditForm();
            await Promise.allSettled([loadUsage(), loadAudit()]);
        } else if (e.target.id === 'ges-pmt-mem-project-form') {
            e.preventDefault();
            const pidInput = container.querySelector('#ges-pmt-mem-project');
            const nextPid = pidInput ? String(pidInput.value || '').trim() : '';
            state.memberships.projectId = nextPid;
            await loadProjectMemberships(nextPid);
        } else if (e.target.id === 'ges-pmt-mem-grant-form') {
            e.preventDefault();
            const userInput = container.querySelector('#ges-pmt-mem-username');
            const roleSel = container.querySelector('#ges-pmt-mem-role');
            const uname = userInput ? String(userInput.value || '').trim() : '';
            const mrole = roleSel ? String(roleSel.value || 'kb_reader').trim().toLowerCase() : 'kb_reader';
            state.memberships.form.username = uname;
            state.memberships.form.membership_role = mrole;
            await saveProjectMembership(uname, mrole);
        } else if (e.target.id === 'ges-pmt-live-form') {
            e.preventDefault();
            const projectInput = container.querySelector('#ges-pmt-live-project');
            if (projectInput) {
                state.live.projectId = String(projectInput.value || '').trim();
            }
            syncLiveRefreshTimer();
            await loadLiveSessions();
        }
    });

    container.addEventListener('click', async (e) => {
        const btn = e.target?.closest?.('[data-ges-pmt-action]');
        if (!btn || !container.contains(btn)) return;
        const action = btn.getAttribute('data-ges-pmt-action');

        if (action === 'rotate-seed-token') {
            await triggerSeedTokenUnlock();
        } else if (action === 'switch-tab') {
            const tab = btn.getAttribute('data-tab') || 'presets';
            state.activeTab = tab;
            if (tab !== 'live') {
                clearLiveRefreshTimer();
            }
            renderMain();
            if (tab === 'directory' && state.users.length === 0 && !state.loading.users) {
                await loadUsers();
            } else if (tab === 'memberships') {
                await loadProjectMemberships(state.memberships.projectId || defaultProjectValue());
            } else if (tab === 'usage-audit') {
                readUsageAuditForm();
                if (state.usageProjectId) {
                    await Promise.allSettled([loadUsage(), loadAudit()]);
                }
            } else if (tab === 'live') {
                syncLiveRefreshTimer();
                await loadLiveSessions({ silent: true });
            }
        } else if (action === 'revoke-membership') {
            const uname = btn.getAttribute('data-username') || '';
            if (uname) {
                await revokeProjectMembership(uname);
            }
        } else if (action === 'preset-card') {
            const preset = btn.getAttribute('data-preset') || 'developer';
            openCreateModal(preset);
        } else if (action === 'open-create') {
            openCreateModal(state.selectedPreset);
        } else if (action === 'edit-user') {
            openEditModal(btn.getAttribute('data-username') || '');
        } else if (action === 'toggle-status') {
            await toggleUserStatus(
                btn.getAttribute('data-username') || '',
                btn.getAttribute('data-status') || ''
            );
        } else if (action === 'reset-password') {
            openResetModal(btn.getAttribute('data-username') || '');
        } else if (action === 'open-keys') {
            await openKeysDrawer(btn.getAttribute('data-username') || '');
        } else if (action === 'open-permissions') {
            await openPermissionsModal(btn.getAttribute('data-username') || '');
        } else if (action === 'offboard-user') {
            openOffboardModal(btn.getAttribute('data-username') || '');
        } else if (action === 'refresh-usage-audit') {
            readUsageAuditForm();
            await Promise.allSettled([loadUsage(), loadAudit()]);
        } else if (action === 'refresh-users') {
            await loadUsers();
        } else if (action === 'cancel-live-call') {
            await cancelLiveCall(btn.getAttribute('data-request-id') || '');
        } else if (action === 'create-role') {
            openRoleCreateModal();
        } else if (action === 'edit-role') {
            openRoleEditModal(btn.getAttribute('data-role-id') || '');
        } else if (action === 'delete-role') {
            await deleteRolePreset(btn.getAttribute('data-role-id') || '');
        } else if (action === 'reset-roles') {
            await resetDefaultRolePresets();
        }
    });
}

function readUsageAuditForm() {
    if (!hostContainer) return;
    const projectInput = hostContainer.querySelector('#ges-pmt-usage-project');
    const daysInput = hostContainer.querySelector('#ges-pmt-usage-days');
    const limitInput = hostContainer.querySelector('#ges-pmt-audit-limit');
    if (projectInput) state.usageProjectId = String(projectInput.value || '').trim();
    if (daysInput) {
        const d = Number(daysInput.value);
        state.usageDays = Number.isFinite(d) && d >= 1 ? Math.min(365, Math.floor(d)) : 7;
    }
    if (limitInput) {
        const l = Number(limitInput.value);
        state.auditLimit = Number.isFinite(l) && l >= 1 ? Math.min(500, Math.floor(l)) : 100;
    }
}

function resolveHostContainer(payload) {
    let el = payload?.container || payload?.tabEl || null;
    if (!el && typeof document !== 'undefined') {
        el = document.getElementById('pmTeamWorkbenchTab') || document.getElementById('pmTeamTab');
    }
    if (el && el !== hostContainer) {
        hostContainer = el;
        bindEvents(hostContainer);
    }
    return hostContainer;
}

async function onActivate(payload = {}) {
    injectStyles();
    resolveHostContainer(payload);

    const ctx = payload.context || PBWorkbench.getContext();
    const nextProj = ctx?.projectId || 'default';
    const nextSrc = ctx?.sourceId || '';
    const nextBr = ctx?.branch || 'main';
    const ctxChanged = state.projectId !== nextProj || state.sourceId !== nextSrc || state.branch !== nextBr;

    if (ctxChanged) {
        state.projectId = nextProj;
        state.sourceId = nextSrc;
        state.branch = nextBr;
        const validCtxProject = nextProj && nextProj !== 'default' && nextProj !== '*' && nextProj !== '__none__'
            ? nextProj
            : '';
        state.presetsProjectId = validCtxProject;
        state.filters.projectId = validCtxProject;
        state.usageProjectId = validCtxProject;
        state.memberships.projectId = validCtxProject;
        state.memberships.items = [];
        state.memberships.error = '';
        state.presets = [];
        state.legacyRoles = [];
        state.projectPolicy = null;
        state.users = [];
        state.usage = null;
        state.audit = null;
        state.live.data = null;
        state.live.error = '';
        state.live.projectId = validCtxProject;
        state.live.loadedAt = '';
        clearLiveRefreshTimer();
        state.forbidden = false;
        state.forbiddenDetail = '';
        contextDirty = true;
    }

    const activeMrole = getActiveMembershipRole(state.projectId);
    if (activeMrole === 'kb_reader' || activeMrole === 'doc_reader') {
        state.membershipRestrictedRole = activeMrole;
        clearLiveRefreshTimer();
        renderMain();
        return;
    }
    state.membershipRestrictedRole = '';

    const searchParams = payload.searchParams
        || (typeof window !== 'undefined' ? new URLSearchParams(window.location.search) : new URLSearchParams());
    const viewParam = searchParams.get('view') || searchParams.get('tab');
    if (viewParam === 'directory' || viewParam === 'users') state.activeTab = 'directory';
    else if (viewParam === 'memberships' || viewParam === 'sharing' || viewParam === 'access') state.activeTab = 'memberships';
    else if (viewParam === 'usage' || viewParam === 'audit' || viewParam === 'usage-audit') state.activeTab = 'usage-audit';
    else if (viewParam === 'live' || viewParam === 'live-calls' || viewParam === 'calls') state.activeTab = 'live';

    if (isLeadOnlyActor(state.projectId)) {
        state.activeTab = 'memberships';
        renderMain();
        await loadProjectMemberships(state.memberships.projectId || defaultProjectValue());
        return;
    }

    if (state.forbidden) {
        clearLiveRefreshTimer();
        renderMain();
        return;
    }

    const shouldReload = contextDirty || state.presets.length === 0 || state.users.length === 0;
    renderMain();
    if (shouldReload && !(state.loading.presets || state.loading.users)) {
        contextDirty = false;
        await Promise.allSettled([loadPresets(), loadUsers()]);
        if (state.forbidden) return;
        if (state.activeTab === 'memberships') {
            await loadProjectMemberships(state.memberships.projectId || defaultProjectValue());
        } else if (state.activeTab === 'usage-audit' && state.usageProjectId) {
            await Promise.allSettled([loadUsage(), loadAudit()]);
        }
    } else if (!shouldReload && state.activeTab === 'memberships') {
        await loadProjectMemberships(state.memberships.projectId || defaultProjectValue());
    } else if (!shouldReload && state.activeTab === 'usage-audit' && state.usageProjectId && (!state.usage || !state.audit)) {
        await Promise.allSettled([loadUsage(), loadAudit()]);
    }
    if (state.activeTab === 'live' && !state.forbidden) {
        syncLiveRefreshTimer();
        if (!state.live.loading) {
            await loadLiveSessions({ silent: true });
        }
    } else {
        clearLiveRefreshTimer();
    }
}

export async function init({ workbench, container, route } = {}) {
    if (!initialized) {
        initialized = true;
        injectStyles();
        hostContainer = container || (typeof document !== 'undefined'
            ? (document.getElementById('pmTeamWorkbenchTab') || document.getElementById('pmTeamTab'))
            : null);
        if (hostContainer) {
            bindEvents(hostContainer);
        }
    } else if (container && container !== hostContainer) {
        hostContainer = container;
        bindEvents(hostContainer);
    }
    // Touch optional args to keep signature parity with app.js loader.
    void workbench;
    void route;
}

PBWorkbench.registerTabHooks('pmTeamWorkbenchTab', onActivate);
PBWorkbench.registerTabHooks('pmTeamTab', onActivate);

PBWorkbench.subscribeContext((nextCtx) => {
    const nextProj = nextCtx?.projectId || 'default';
    const nextSrc = nextCtx?.sourceId || '';
    const nextBr = nextCtx?.branch || 'main';
    if (nextProj === state.projectId && nextSrc === state.sourceId && nextBr === state.branch) return;

    state.projectId = nextProj;
    state.sourceId = nextSrc;
    state.branch = nextBr;
    const validCtxProject = nextProj && nextProj !== 'default' && nextProj !== '*' && nextProj !== '__none__'
        ? nextProj
        : '';
    state.presetsProjectId = validCtxProject;
    state.filters.projectId = validCtxProject;
    state.usageProjectId = validCtxProject;
    state.memberships.projectId = validCtxProject;
    state.memberships.items = [];
    state.memberships.error = '';
    state.presets = [];
    state.legacyRoles = [];
    state.projectPolicy = null;
    state.users = [];
    state.usage = null;
    state.audit = null;
    state.live.data = null;
    state.live.error = '';
    state.live.projectId = validCtxProject;
    state.live.loadedAt = '';
    clearLiveRefreshTimer();
    const nextMrole = getActiveMembershipRole(nextProj);
    state.membershipRestrictedRole = (nextMrole === 'kb_reader' || nextMrole === 'doc_reader') ? nextMrole : '';
    contextDirty = true;

    if (hostContainer && hostContainer.classList.contains('active')) {
        if (state.membershipRestrictedRole) {
            renderMain();
            return;
        }
        if (isLeadOnlyActor(nextProj)) {
            state.activeTab = 'memberships';
            contextDirty = false;
            renderMain();
            loadProjectMemberships(validCtxProject);
            return;
        }
        if (!state.forbidden) {
            contextDirty = false;
            renderMain();
            Promise.allSettled([loadPresets(), loadUsers()]);
            if (state.activeTab === 'memberships') {
                loadProjectMemberships(validCtxProject);
            } else if (state.activeTab === 'live') {
                syncLiveRefreshTimer();
                loadLiveSessions({ silent: true });
            }
        }
    }
});

function rerenderForLocale(nextRaw) {
    const next = String(nextRaw || '').trim().toLowerCase();
    if (next.startsWith('en')) lastEventLocale = 'en';
    else if (next.startsWith('vi')) lastEventLocale = 'vi';
    else lastEventLocale = '';
    if (hostContainer && hostContainer.classList.contains('active')) {
        renderMain();
    }
    if (state.modal && (state.modal.type === 'secret' || state.modal.type === 'permissions' || state.modal.type === 'offboard-result')) {
        renderModal();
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
        state.forbidden = false;
        state.forbiddenDetail = '';
        state.unlocking = false;
        state.presets = [];
        state.legacyRoles = [];
        state.users = [];
        contextDirty = true;
        if (hostContainer && hostContainer.classList.contains('active')) {
            contextDirty = false;
            renderMain();
            Promise.allSettled([loadPresets(), loadUsers()]).then(() => {
                if (state.forbidden) return;
                if (state.activeTab === 'usage-audit' && state.usageProjectId) {
                    Promise.allSettled([loadUsage(), loadAudit()]);
                } else if (state.activeTab === 'live') {
                    syncLiveRefreshTimer();
                    loadLiveSessions({ silent: true });
                }
            });
        }
    });
}

export { onActivate };
export default { init, onActivate };
