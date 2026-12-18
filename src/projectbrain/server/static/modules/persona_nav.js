/**
 * ProjectBrain v3.1 Persona Switcher, Role-Scoped Navigation & Notification Bell
 *
 * Responsibilities:
 * - Renders Persona Switcher in top header (`#personaSwitcherSlot`) populated from `/auth/me`
 *   and switches active persona via `POST /auth/me/active-persona`.
 * - Filters sidebar domain groups and enforces strict `/app/portal` redirection for `portal:only`
 *   (`client`) accounts, hiding technical domains (`Code & Knowledge`, `Platform & QA`, `Settings & IAM`, etc.).
 * - Renders lightweight Notification Bell (`#notificationBellSlot`) backed by `GET /notifications/feed`.
 */

import { PBWorkbench } from './workbench_bridge.js';

const PERSONA_META = {
    developer: { label: 'Developer', icon: 'fa-code', defaultRoute: '/app/overview' },
    pm: { label: 'PM / Delivery', icon: 'fa-rocket', defaultRoute: '/app/copilot' },
    ba: { label: 'Business Analyst', icon: 'fa-list-check', defaultRoute: '/app/ba/workspace' },
    qc: { label: 'QC / QA', icon: 'fa-flask-vial', defaultRoute: '/app/qa/workbench' },
    tech_lead: { label: 'Tech Lead', icon: 'fa-shield-halved', defaultRoute: '/app/docs?view=approvals' },
    client: { label: 'Client Portal', icon: 'fa-building-user', defaultRoute: '/app/portal' }
};

const TECHNICAL_DOMAINS_HIDDEN_FOR_PORTAL = new Set([
    'workspace',
    'ba',
    'qa',
    'delivery',
    'graph',
    'platform',
    'settings',
    'Workspace',
    'Workspace & Copilot',
    'BA & Specs',
    'QC & UAT',
    'PM & Delivery',
    'Delivery & AI Learning',
    'Code & Knowledge',
    'Platform & QA',
    'Settings & IAM',
    'Engineering & Admin'
]);

const PERSONA_PRIMARY_DOMAIN = {
    developer: 'workspace',
    pm: 'delivery',
    ba: 'ba',
    qc: 'qa',
    tech_lead: 'workspace',
    client: 'portal'
};

let initialized = false;
let notificationsOpen = false;
let notificationsLoading = false;
let lastNotifications = [];
let bellDocumentClickBound = false;

function formatRelativeTime(epochOrIso) {
    if (!epochOrIso) return '';
    const num = Number(epochOrIso);
    const dt = Number.isFinite(num)
        ? new Date(num > 1e11 ? num : num * 1000)
        : new Date(epochOrIso);
    if (Number.isNaN(dt.getTime())) return '';
    const diffSec = Math.max(0, Math.floor((Date.now() - dt.getTime()) / 1000));
    if (diffSec < 60) return 'just now';
    if (diffSec < 3600) return `${Math.floor(diffSec / 60)}m ago`;
    if (diffSec < 86400) return `${Math.floor(diffSec / 3600)}h ago`;
    return dt.toLocaleDateString();
}

function getPersonaLabel(personaKey) {
    const key = String(personaKey || 'developer').toLowerCase();
    return PERSONA_META[key]?.label || key.replace(/_/g, ' ');
}

function getPersonaDefaultRoute(personaKey) {
    const key = String(personaKey || 'developer').toLowerCase();
    return PERSONA_META[key]?.defaultRoute || '/app/overview';
}

/**
 * Enforce strict portal-only guard for `client` (`portal:only`) accounts.
 * Returns the sanitized target route path (always `/app/portal` when restricted).
 */
export function enforcePortalRouteGuard(routePath) {
    if (!PBWorkbench.isPortalOnly()) return routePath;
    const normalized = String(routePath || '/app/portal').split('?')[0];
    if (normalized === '/app/portal' || normalized === '/login' || normalized === '/register') {
        return routePath;
    }
    return '/app/portal';
}

/**
 * Filter sidebar domains/nav links and header controls for the current account/persona.
 */
export function applyPersonaNavVisibility(accountInput = null) {
    const account = accountInput || PBWorkbench.getAccount();
    const isPortalOnly = PBWorkbench.isPortalOnly();
    const activePersona = (account?.active_persona || account?.primary_persona || 'developer').toLowerCase();
    const primaryDomain = PERSONA_PRIMARY_DOMAIN[activePersona] || 'workspace';

    // Filter sidebar domain groups
    const domainGroups = document.querySelectorAll('.nav-menu .nav-domain-group');
    domainGroups.forEach(group => {
        const domainSlug = group.getAttribute('data-domain-slug') || '';
        const domainLabel = (group.querySelector('.nav-domain-label')?.textContent || '').trim();
        const isPortalGroup = domainSlug === 'portal' || domainLabel === 'Client Portal';

        if (isPortalOnly) {
            const shouldHide = !isPortalGroup || TECHNICAL_DOMAINS_HIDDEN_FOR_PORTAL.has(domainSlug) || TECHNICAL_DOMAINS_HIDDEN_FOR_PORTAL.has(domainLabel);
            group.hidden = shouldHide;
            group.style.display = shouldHide ? 'none' : '';
        } else {
            group.hidden = false;
            group.style.display = '';
        }

        group.setAttribute('data-persona-primary', domainSlug === primaryDomain ? 'true' : 'false');
    });

    // Hide Engineering & Admin collapsible group completely for portal:only (client) users
    const navAdvancedGroup = document.getElementById('navAdvancedGroup');
    if (navAdvancedGroup) {
        navAdvancedGroup.hidden = isPortalOnly;
        navAdvancedGroup.style.display = isPortalOnly ? 'none' : '';
    }

    // Filter individual menu links inside visible groups
    document.querySelectorAll('.nav-menu .menu-link').forEach(link => {
        if (link.getAttribute('data-redundant-hidden') === 'true') {
            link.hidden = true;
            link.style.display = 'none';
            return;
        }
        const route = link.getAttribute('data-route') || '';
        const isAdminLink = link.id === 'btnTabAuth';
        if (isPortalOnly) {
            const allowed = route === '/app/portal' || link.getAttribute('data-portal-allowed') === 'true';
            link.hidden = !allowed;
            link.style.display = allowed ? 'flex' : 'none';
        } else if (!isAdminLink) {
            link.hidden = false;
            link.style.display = 'flex';
        }
    });

    // Hide technical header controls when portal:only
    const portalHiddenIds = [
        'sourceSelectorContainer',
        'branchSelectorContainer',
        'btnAddProject',
        'btnOpenCommandPalette',
        'headerHardwareBadge',
        'btnQuickProfile'
    ];
    portalHiddenIds.forEach(id => {
        const el = document.getElementById(id);
        if (!el) return;
        if (isPortalOnly) {
            el.hidden = true;
            el.dataset.hiddenByPortal = 'true';
        } else if (el.dataset.hiddenByPortal === 'true') {
            el.hidden = false;
            delete el.dataset.hiddenByPortal;
        }
    });

    // If portal:only user is currently on a non-portal route, immediately redirect to /app/portal
    if (isPortalOnly && account) {
        const curPath = window.location.pathname;
        if (curPath.startsWith('/app/') && curPath !== '/app/portal') {
            PBWorkbench.navigateTo('/app/portal', { replace: true, skipTransition: true });
        }
    }
}

/**
 * Render the Persona Switcher dropdown in `#personaSwitcherSlot`.
 */
function renderPersonaSwitcher(account) {
    const slot = document.getElementById('personaSwitcherSlot');
    if (!slot) return;

    if (!account) {
        slot.hidden = true;
        slot.innerHTML = '';
        return;
    }

    const allowed = Array.isArray(account.allowed_personas) && account.allowed_personas.length > 0
        ? account.allowed_personas
        : [account.active_persona || account.primary_persona || 'developer'];
    const current = (account.active_persona || account.primary_persona || allowed[0] || 'developer').toLowerCase();
    const esc = PBWorkbench.escapeHTML;

    slot.hidden = false;

    if (allowed.length <= 1) {
        const icon = PERSONA_META[current]?.icon || 'fa-user-tag';
        slot.innerHTML = `
            <span class="persona-badge-pill" title="Active persona: ${esc(getPersonaLabel(current))}" style="display:inline-flex;align-items:center;gap:0.4rem;padding:0.28rem 0.65rem;border-radius:999px;border:1px solid var(--border-subtle);background:var(--bg-elevated);font-size:0.78rem;font-weight:600;color:var(--text-primary);">
                <i class="fa-solid ${esc(icon)}" aria-hidden="true" style="color:var(--brand);"></i>
                <span>${esc(getPersonaLabel(current))}</span>
            </span>
        `;
        return;
    }

    const optionsHtml = allowed.map(p => {
        const key = String(p).toLowerCase();
        const selected = key === current ? ' selected' : '';
        return `<option value="${esc(key)}"${selected}>${esc(getPersonaLabel(key))}</option>`;
    }).join('');

    slot.innerHTML = `
        <div class="persona-switcher-control" style="display:inline-flex;align-items:center;gap:0.4rem;padding:0.2rem 0.55rem;border-radius:var(--radius-sm);border:1px solid var(--border-subtle);background:var(--bg-elevated);">
            <i class="fa-solid ${esc(PERSONA_META[current]?.icon || 'fa-user-tag')}" aria-hidden="true" style="color:var(--brand);font-size:0.8rem;"></i>
            <label for="headerPersonaSelect" class="visually-hidden">Active Persona</label>
            <select id="headerPersonaSelect" aria-label="Switch active persona" style="background:transparent;border:none;color:var(--text-primary);font-size:0.8rem;font-weight:600;cursor:pointer;outline:none;">
                ${optionsHtml}
            </select>
        </div>
    `;

    const selectEl = slot.querySelector('#headerPersonaSelect');
    if (selectEl) {
        selectEl.addEventListener('change', async (e) => {
            const nextPersona = String(e.target.value || '').trim().toLowerCase();
            if (!nextPersona || nextPersona === current) return;

            selectEl.disabled = true;
            try {
                const res = await PBWorkbench.apiFetch('/auth/me/active-persona', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ persona: nextPersona })
                });

                if (!res.ok) {
                    const errMsg = await PBWorkbench.extractApiError(res, 'Failed to switch persona.');
                    throw new Error(errMsg);
                }

                await PBWorkbench.refreshAccount();
                PBWorkbench.showToast(`Switched persona to ${getPersonaLabel(nextPersona)}`, 'success', 2600);

                const dest = getPersonaDefaultRoute(nextPersona);
                if (dest) {
                    PBWorkbench.navigateTo(dest, { replace: false });
                }
            } catch (err) {
                selectEl.value = current;
                PBWorkbench.showToast(err.message || 'Could not switch persona.', 'warning');
            } finally {
                selectEl.disabled = false;
            }
        });
    }
}

/**
 * Render the Notification Bell & dropdown feed in `#notificationBellSlot`.
 */
function renderNotificationBellShell(account) {
    const slot = document.getElementById('notificationBellSlot');
    if (!slot) return;

    if (!account) {
        slot.hidden = true;
        slot.innerHTML = '';
        notificationsOpen = false;
        return;
    }

    slot.hidden = false;
    if (slot.querySelector('#btnNotificationBell')) {
        return;
    }

    slot.style.position = 'relative';
    slot.innerHTML = `
        <button type="button" id="btnNotificationBell" class="btn-icon-only" aria-label="Notifications" aria-expanded="false" aria-controls="notificationFeedDropdown" title="Notifications" style="position:relative;">
            <i class="fa-regular fa-bell" aria-hidden="true"></i>
            <span id="notificationUnreadBadge" class="notification-unread-badge mono-num" hidden style="position:absolute;top:-3px;right:-3px;min-width:16px;height:16px;padding:0 4px;border-radius:999px;background:var(--danger);color:#fff;font-size:0.65rem;font-weight:700;display:inline-flex;align-items:center;justify-content:center;line-height:1;">0</span>
        </button>
        <div id="notificationFeedDropdown" role="region" aria-label="Notifications feed" hidden style="position:absolute;top:calc(100% + 8px);right:0;width:340px;max-height:420px;overflow-y:auto;background:var(--bg-surface);border:1px solid var(--border-strong);border-radius:var(--radius-md);box-shadow:var(--shadow-overlay);z-index:1200;padding:0.75rem;">
            <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:0.6rem;padding-bottom:0.5rem;border-bottom:1px solid var(--border-subtle);">
                <strong style="font-size:0.85rem;color:var(--text-primary);"><i class="fa-regular fa-bell" aria-hidden="true"></i> Notifications</strong>
                <button type="button" id="btnRefreshNotifications" class="btn btn-secondary btn-sm" style="padding:0.2rem 0.5rem;font-size:0.72rem;">
                    <i class="fa-solid fa-rotate" aria-hidden="true"></i> Refresh
                </button>
            </div>
            <div id="notificationFeedList" style="display:flex;flex-direction:column;gap:0.45rem;">
                <div class="placeholder-item" style="font-size:0.8rem;">No unread notifications.</div>
            </div>
        </div>
    `;

    const btnBell = slot.querySelector('#btnNotificationBell');
    const dropdown = slot.querySelector('#notificationFeedDropdown');
    const btnRefresh = slot.querySelector('#btnRefreshNotifications');

    const closeDropdown = () => {
        notificationsOpen = false;
        if (dropdown) dropdown.hidden = true;
        if (btnBell) btnBell.setAttribute('aria-expanded', 'false');
    };

    if (btnBell) {
        btnBell.addEventListener('click', (e) => {
            e.stopPropagation();
            notificationsOpen = !notificationsOpen;
            if (dropdown) dropdown.hidden = !notificationsOpen;
            btnBell.setAttribute('aria-expanded', notificationsOpen ? 'true' : 'false');
            if (notificationsOpen) {
                fetchNotificationsFeed();
            }
        });
    }

    if (btnRefresh) {
        btnRefresh.addEventListener('click', (e) => {
            e.stopPropagation();
            fetchNotificationsFeed();
        });
    }

    if (!bellDocumentClickBound) {
        bellDocumentClickBound = true;
        document.addEventListener('click', (e) => {
            if (!notificationsOpen) return;
            const hostSlot = document.getElementById('notificationBellSlot');
            if (hostSlot && !hostSlot.contains(e.target)) {
                closeDropdown();
            }
        });
        document.addEventListener('keydown', (e) => {
            if (e.key === 'Escape' && notificationsOpen) {
                closeDropdown();
            }
        });
    }
}

function updateNotificationUI(items = [], unreadCount = null) {
    const badge = document.getElementById('notificationUnreadBadge');
    const listEl = document.getElementById('notificationFeedList');
    const esc = PBWorkbench.escapeHTML;

    const count = unreadCount !== null && unreadCount !== undefined
        ? Number(unreadCount)
        : items.filter(it => it && it.unread !== false && it.read !== true).length;

    if (badge) {
        if (count > 0) {
            badge.textContent = count > 99 ? '99+' : String(count);
            badge.hidden = false;
            badge.style.display = 'inline-flex';
        } else {
            badge.hidden = true;
            badge.style.display = 'none';
        }
    }

    if (!listEl) return;
    if (!items || items.length === 0) {
        listEl.innerHTML = '<div class="placeholder-item" style="font-size:0.8rem;padding:0.5rem 0;">All caught up — no pending notifications.</div>';
        return;
    }

    listEl.innerHTML = items.map(item => {
        const title = item.title || item.summary || item.message || 'Notification';
        const body = item.body || item.detail || '';
        const category = item.category || item.type || 'info';
        const ts = formatRelativeTime(item.created_at || item.updated_at || item.timestamp);
        const route = typeof item.route === 'string' && item.route.startsWith('/app/') ? item.route : '';
        const severityClass = category === 'alert' || category === 'waiver_expiring' ? 'warning' : 'info';

        const inner = `
            <div style="display:flex;align-items:center;justify-content:space-between;gap:0.4rem;margin-bottom:0.2rem;">
                <span class="status-tag ${esc(severityClass)}" style="font-size:0.68rem;">${esc(category)}</span>
                <span style="font-size:0.7rem;color:var(--text-muted);">${esc(ts)}</span>
            </div>
            <div style="font-size:0.8rem;font-weight:600;color:var(--text-primary);">${esc(title)}</div>
            ${body ? `<div style="font-size:0.75rem;color:var(--text-muted);margin-top:0.15rem;">${esc(body)}</div>` : ''}
        `;

        if (route) {
            return `<a href="${esc(route)}" data-route="${esc(route)}" data-route-link style="display:block;text-decoration:none;padding:0.5rem;border-radius:var(--radius-sm);border:1px solid var(--border-subtle);background:var(--bg-elevated);">${inner}</a>`;
        }
        return `<div style="padding:0.5rem;border-radius:var(--radius-sm);border:1px solid var(--border-subtle);background:var(--bg-elevated);">${inner}</div>`;
    }).join('');
}

export async function fetchNotificationsFeed() {
    if (notificationsLoading) return;
    const account = PBWorkbench.getAccount();
    if (!account) return;

    const { projectId } = PBWorkbench.getContext();
    const listEl = document.getElementById('notificationFeedList');
    if (notificationsOpen && listEl && lastNotifications.length === 0) {
        listEl.innerHTML = '<div class="placeholder-item" style="font-size:0.8rem;"><i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> Loading feed...</div>';
    }

    notificationsLoading = true;
    try {
        const params = new URLSearchParams({ project_id: projectId || 'default', limit: '20' });
        const res = await PBWorkbench.apiFetch(`/notifications/feed?${params.toString()}`, { silentAuth: true });
        if (!res.ok) {
            // Gracefully stay quiet if notifications endpoint is not yet mounted (404) or forbidden
            updateNotificationUI([], 0);
            return;
        }
        const data = await res.json();
        const items = Array.isArray(data?.notifications)
            ? data.notifications
            : (Array.isArray(data?.items) ? data.items : (Array.isArray(data) ? data : []));
        lastNotifications = items;
        const unreadCount = typeof data?.unread_count === 'number' ? data.unread_count : null;
        updateNotificationUI(items, unreadCount);
    } catch (_) {
        // Silent fail during Wave 1 before backend route mounts
        updateNotificationUI([], 0);
    } finally {
        notificationsLoading = false;
    }
}

/**
 * Sync Persona Switcher, sidebar visibility, and Notification Bell for the active account.
 */
export function syncPersonaNav(accountInput = null) {
    const account = accountInput ?? PBWorkbench.getAccount();
    renderPersonaSwitcher(account);
    renderNotificationBellShell(account);
    applyPersonaNavVisibility(account);
    if (account) {
        fetchNotificationsFeed();
    }
}

/**
 * Initialize persona navigation subscribers once.
 */
export function initPersonaNav() {
    if (initialized) return;
    initialized = true;

    PBWorkbench.subscribeAccount((account) => {
        syncPersonaNav(account);
    });

    PBWorkbench.subscribeContext(() => {
        if (PBWorkbench.getAccount()) {
            fetchNotificationsFeed();
        }
    });

    void (async () => {
        try {
            const mod = await import('./doc_scope_picker.js?v=3.2.5');
            mod.initDocScopePicker();
        } catch {}
    })();
}

export default {
    initPersonaNav,
    syncPersonaNav,
    applyPersonaNavVisibility,
    enforcePortalRouteGuard,
    fetchNotificationsFeed
};
