/**
 * ProjectBrain GES — Ownership, Software License & Vietnam Security Compliance Modal
 *
 * Self-initializing ES module (Air-Gap offline, zero inline handlers, DOM built via createElement + textContent).
 * Backed by GET /legal/info and GET /legal/document/{doc_key}.
 */

const LEGAL_INFO_ENDPOINT = '/legal/info';
const LEGAL_DOC_ENDPOINT_PREFIX = '/legal/document/';

const DEFAULT_DOC_KEY = 'license';
const ALLOWED_DOC_KEYS = new Set([
    'license',
    'vn_compliance',
    'circulation',
    'security',
    'notice',
    'third_party',
]);

const DEFAULT_TAB_TITLES = {
    license: 'Giấy phép Bản quyền Phần mềm (LICENSE)',
    vn_compliance: 'Tuân thủ Bảo mật & Dữ liệu Cá nhân Việt Nam',
    circulation: 'Quy định Lưu hành & Phân phối Nội bộ',
    security: 'Chính sách An toàn Thông tin & Báo cáo Lỗ hổng',
    notice: 'Ghi nhận Mã nguồn mở (NOTICE)',
    third_party: 'Danh mục Giấy phép Bên thứ ba (Third-Party)',
};

const DEFAULT_TECHNICAL_CONTROLS = [
    'Air-Gap Local ODC',
    'DLP chặn secret',
    'Audit metadata-only',
    'Workspace Jail',
];

const CONTROL_LABELS = {
    air_gap_local_odc: 'Air-Gap Local ODC',
    air_gap: 'Air-Gap Local ODC',
    local_only: 'Air-Gap Local ODC',
    dlp_secret_redaction: 'DLP chặn secret',
    dlp_enabled: 'DLP chặn secret',
    secret_redaction: 'DLP chặn secret',
    audit_metadata_only: 'Audit metadata-only',
    metadata_only_audit: 'Audit metadata-only',
    workspace_jail: 'Workspace Jail',
    workspace_isolation: 'Workspace Jail',
};

let initialized = false;
let legalInfoCache = null;
let legalInfoPromise = null;
const docCache = new Map();
let activeDocKey = DEFAULT_DOC_KEY;
let activeDocText = '';
let loadRequestSeq = 0;
let copyResetTimer = null;
let lastTriggerEl = null;

function normalizeDocKey(rawKey) {
    const clean = String(rawKey || '').trim().toLowerCase();
    return ALLOWED_DOC_KEYS.has(clean) ? clean : DEFAULT_DOC_KEY;
}

function asNonEmptyString(value) {
    if (typeof value !== 'string') return '';
    return value.trim();
}

function normalizeFrameworks(raw) {
    if (!Array.isArray(raw)) return [];
    const items = [];
    for (const entry of raw) {
        if (typeof entry === 'string') {
            const text = entry.trim();
            if (text) items.push(text);
        } else if (entry && typeof entry === 'object') {
            const code = asNonEmptyString(entry.code || entry.id);
            const name = asNonEmptyString(entry.label || entry.name || entry.title);
            const combined = code && name && !name.includes(code)
                ? `${code} · ${name}`
                : (name || code);
            if (combined) items.push(combined);
        }
    }
    return items;
}

function normalizeTechnicalControls(raw) {
    if (Array.isArray(raw)) {
        const items = [];
        for (const entry of raw) {
            if (typeof entry === 'string') {
                const text = entry.trim();
                if (text) items.push(CONTROL_LABELS[text] || text);
            } else if (entry && typeof entry === 'object') {
                if (entry.enabled === false || entry.active === false) continue;
                const label = asNonEmptyString(entry.label || entry.name || entry.title || entry.id);
                if (label) items.push(CONTROL_LABELS[label] || label);
            }
        }
        return items.length ? items : DEFAULT_TECHNICAL_CONTROLS;
    }

    if (raw && typeof raw === 'object') {
        const items = [];
        for (const [key, val] of Object.entries(raw)) {
            if (val === false || val === null || val === undefined) continue;
            if (typeof val === 'string' && val.trim()) {
                items.push(val.trim());
            } else if (val && typeof val === 'object') {
                if (val.enabled === false || val.active === false) continue;
                const label = asNonEmptyString(val.label || val.name || val.title) || CONTROL_LABELS[key] || key;
                items.push(label);
            } else {
                items.push(CONTROL_LABELS[key] || key.replace(/_/g, ' '));
            }
        }
        return items.length ? items : DEFAULT_TECHNICAL_CONTROLS;
    }

    return DEFAULT_TECHNICAL_CONTROLS;
}

function formatContactSummary(info) {
    const contact = (info && typeof info.contact === 'object' && info.contact !== null)
        ? info.contact
        : {};
    const parts = [];
    const email = asNonEmptyString(contact.email || contact.security_email || contact.dpo_email || info?.contact_email);
    const phone = asNonEmptyString(contact.phone || contact.hotline || info?.contact_phone);
    const address = asNonEmptyString(contact.address || contact.location || info?.contact_address);

    if (email) parts.push(`Email: ${email}`);
    if (phone) parts.push(`ĐT: ${phone}`);
    if (address) parts.push(`Địa chỉ: ${address}`);

    if (!parts.length) {
        const fallback = asNonEmptyString(contact.dpo || contact.name || info?.dpo_contact);
        if (fallback) parts.push(fallback);
    }

    return parts.length ? parts.join(' · ') : 'Liên hệ quản trị viên bảo mật nội bộ ODC';
}

function clearElement(el) {
    while (el && el.firstChild) {
        el.removeChild(el.firstChild);
    }
}

function createMetaItem(labelText, valueText, isWide = false) {
    const item = document.createElement('div');
    item.className = isWide ? 'legal-meta-item is-wide' : 'legal-meta-item';

    const label = document.createElement('span');
    label.className = 'legal-meta-label';
    label.textContent = labelText;

    const value = document.createElement('span');
    value.className = 'legal-meta-value';
    value.textContent = valueText;

    item.appendChild(label);
    item.appendChild(value);
    return item;
}

function createBadgesGroup(titleText, items, badgeClass) {
    const group = document.createElement('div');
    group.className = 'legal-badges-group';

    const label = document.createElement('span');
    label.className = 'legal-badges-label';
    label.textContent = titleText;

    const row = document.createElement('div');
    row.className = 'legal-badges-row';

    for (const itemText of items) {
        const chip = document.createElement('span');
        chip.className = `legal-badge ${badgeClass}`;
        chip.textContent = itemText;
        row.appendChild(chip);
    }

    group.appendChild(label);
    group.appendChild(row);
    return group;
}

function hydrateLegalInfo(info) {
    if (!info || typeof info !== 'object') return;

    const owner = asNonEmptyString(
        info.owner || info.copyright_owner || info.copyright_holder || info.author
    ) || 'LÊ QUYẾT CHIẾN';

    const years = asNonEmptyString(info.copyright_years || info.years) || '2025–2026';
    const licenseShort = asNonEmptyString(
        info.license_short || info.license_type || info.license_name || info.license
    ) || 'Bản quyền độc quyền';
    const jurisdiction = asNonEmptyString(
        info.jurisdiction || info.governing_law || info.country
    ) || 'Cộng hòa Xã hội Chủ nghĩa Việt Nam';

    const loginOwnerEl = document.getElementById('loginLegalOwnerText');
    if (loginOwnerEl) {
        loginOwnerEl.textContent = `© ${years} ${owner} · ${licenseShort}`;
    }

    const sidebarLabelEl = document.getElementById('sidebarLegalLabel');
    if (sidebarLabelEl) {
        sidebarLabelEl.textContent = `© ${owner} · Bảo mật VN`;
    }

    const subtitleEl = document.getElementById('legalDialogSubtitle');
    if (subtitleEl) {
        subtitleEl.textContent = `Chủ sở hữu: ${owner} · Phạm vi pháp lý: ${jurisdiction}`;
    }

    const summaryEl = document.getElementById('legalMetaSummary');
    if (!summaryEl) return;

    clearElement(summaryEl);

    const grid = document.createElement('div');
    grid.className = 'legal-meta-grid';
    grid.appendChild(createMetaItem('Chủ sở hữu bản quyền', owner));
    grid.appendChild(createMetaItem('Loại giấy phép', licenseShort));
    grid.appendChild(createMetaItem('Phạm vi pháp lý', jurisdiction));
    grid.appendChild(createMetaItem('Liên hệ sự cố / DPO', formatContactSummary(info), true));
    summaryEl.appendChild(grid);

    const frameworks = normalizeFrameworks(info.vietnam_frameworks);
    if (frameworks.length) {
        summaryEl.appendChild(
            createBadgesGroup('Khung pháp lý & chuẩn tuân thủ Việt Nam', frameworks, 'is-framework')
        );
    }

    const controls = normalizeTechnicalControls(info.technical_controls);
    if (controls.length) {
        summaryEl.appendChild(
            createBadgesGroup('Chốt kỹ thuật bảo mật đang bật', controls, 'is-control')
        );
    }
}

async function fetchLegalInfo() {
    if (legalInfoCache) return legalInfoCache;
    if (legalInfoPromise) return legalInfoPromise;

    legalInfoPromise = (async () => {
        try {
            const resp = await fetch(LEGAL_INFO_ENDPOINT, {
                method: 'GET',
                headers: { Accept: 'application/json' },
                credentials: 'same-origin',
            });
            if (!resp.ok) return null;
            const data = await resp.json();
            if (data && typeof data === 'object') {
                legalInfoCache = data;
                hydrateLegalInfo(data);
                return data;
            }
            return null;
        } catch (_) {
            return null;
        } finally {
            legalInfoPromise = null;
        }
    })();

    return legalInfoPromise;
}

function updateActiveTabUI(docKey) {
    const tabsContainer = document.getElementById('legalDocTabs');
    if (!tabsContainer) return;

    const buttons = tabsContainer.querySelectorAll('[data-legal-tab]');
    for (const btn of buttons) {
        const isCurrent = btn.getAttribute('data-legal-tab') === docKey;
        btn.setAttribute('aria-selected', isCurrent ? 'true' : 'false');
        btn.classList.toggle('is-active', isCurrent);
    }
}

function renderChecksum(sha256) {
    const checksumEl = document.getElementById('legalDocChecksum');
    if (!checksumEl) return;

    const cleanHash = asNonEmptyString(sha256);
    if (cleanHash) {
        const shortHash = cleanHash.length > 14 ? `${cleanHash.slice(0, 12)}…` : cleanHash;
        checksumEl.textContent = `SHA-256: ${shortHash}`;
        checksumEl.setAttribute('title', `SHA-256 đầy đủ: ${cleanHash}`);
    } else {
        checksumEl.textContent = 'SHA-256: —';
        checksumEl.setAttribute('title', 'Chưa có mã kiểm tra toàn vẹn SHA-256');
    }
}

function renderDocumentState({ title, content, sha256, copyable }) {
    const titleEl = document.getElementById('legalDocTitle');
    const contentEl = document.getElementById('legalDocContent');
    const copyBtn = document.getElementById('btnCopyLegalDoc');

    if (titleEl) {
        titleEl.textContent = title || DEFAULT_TAB_TITLES[activeDocKey] || 'Tài liệu pháp lý';
    }
    if (contentEl) {
        contentEl.textContent = content;
        contentEl.scrollTop = 0;
    }
    renderChecksum(sha256);
    activeDocText = copyable ? content : '';

    if (copyBtn) {
        copyBtn.disabled = !copyable || !activeDocText;
    }
}

async function fetchLegalDocument(docKey) {
    if (docCache.has(docKey)) {
        return docCache.get(docKey);
    }

    const url = `${LEGAL_DOC_ENDPOINT_PREFIX}${encodeURIComponent(docKey)}`;
    const resp = await fetch(url, {
        method: 'GET',
        headers: { Accept: 'application/json' },
        credentials: 'same-origin',
    });

    if (!resp.ok) {
        throw new Error(`HTTP ${resp.status}`);
    }

    const payload = await resp.json();
    const record = {
        doc_key: docKey,
        title: asNonEmptyString(payload?.title || payload?.filename || payload?.label) || DEFAULT_TAB_TITLES[docKey],
        content: typeof payload?.content === 'string'
            ? payload.content
            : (typeof payload?.text === 'string' ? payload.text : ''),
        sha256: asNonEmptyString(payload?.sha256 || payload?.checksum || payload?.sha256_checksum || payload?.hash),
    };

    docCache.set(docKey, record);
    return record;
}

async function selectLegalTab(rawDocKey) {
    const docKey = normalizeDocKey(rawDocKey);
    activeDocKey = docKey;
    updateActiveTabUI(docKey);

    const reqId = ++loadRequestSeq;

    if (docCache.has(docKey)) {
        const cached = docCache.get(docKey);
        renderDocumentState({
            title: cached.title,
            content: cached.content || 'Tài liệu hiện chưa có nội dung.',
            sha256: cached.sha256,
            copyable: Boolean(cached.content),
        });
        return;
    }

    renderDocumentState({
        title: DEFAULT_TAB_TITLES[docKey],
        content: 'Đang tải nội dung tài liệu…',
        sha256: '',
        copyable: false,
    });

    try {
        const record = await fetchLegalDocument(docKey);
        if (reqId !== loadRequestSeq) return;
        renderDocumentState({
            title: record.title,
            content: record.content || 'Tài liệu hiện chưa có nội dung.',
            sha256: record.sha256,
            copyable: Boolean(record.content),
        });
    } catch (_) {
        if (reqId !== loadRequestSeq) return;
        renderDocumentState({
            title: DEFAULT_TAB_TITLES[docKey],
            content: 'Không thể tải tài liệu từ máy chủ (/legal/document). Vui lòng kiểm tra kết nối máy chủ nội bộ và thử lại.',
            sha256: '',
            copyable: false,
        });
    }
}

function openLegalDialog(rawDocKey, triggerEl = null) {
    const dialog = document.getElementById('legalComplianceDialog');
    if (!dialog) return;

    lastTriggerEl = triggerEl || document.activeElement;

    if (!dialog.open) {
        if (typeof dialog.showModal === 'function') {
            dialog.showModal();
        } else {
            dialog.setAttribute('open', '');
        }
    }

    fetchLegalInfo();
    selectLegalTab(rawDocKey);
}

function closeLegalDialog() {
    const dialog = document.getElementById('legalComplianceDialog');
    if (!dialog || !dialog.open) return;

    if (typeof dialog.close === 'function') {
        dialog.close();
    } else {
        dialog.removeAttribute('open');
    }
}

function copyTextFallback(text) {
    const textarea = document.createElement('textarea');
    textarea.value = text;
    textarea.setAttribute('readonly', '');
    textarea.style.position = 'fixed';
    textarea.style.opacity = '0';
    textarea.style.pointerEvents = 'none';
    document.body.appendChild(textarea);
    textarea.select();
    let ok = false;
    try {
        ok = document.execCommand('copy');
    } catch (_) {
        ok = false;
    }
    document.body.removeChild(textarea);
    return ok;
}

async function handleCopyDocument() {
    if (!activeDocText) return;

    const labelEl = document.getElementById('legalCopyLabel');
    let copied = false;

    if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
        try {
            await navigator.clipboard.writeText(activeDocText);
            copied = true;
        } catch (_) {
            copied = copyTextFallback(activeDocText);
        }
    } else {
        copied = copyTextFallback(activeDocText);
    }

    if (labelEl) {
        labelEl.textContent = copied ? 'Đã sao chép' : 'Không thể sao chép';
        if (copyResetTimer) {
            window.clearTimeout(copyResetTimer);
        }
        copyResetTimer = window.setTimeout(() => {
            labelEl.textContent = 'Sao chép';
            copyResetTimer = null;
        }, 1800);
    }
}

function handleTabKeydown(event) {
    const tabsContainer = document.getElementById('legalDocTabs');
    if (!tabsContainer) return;

    const tabs = Array.from(tabsContainer.querySelectorAll('[data-legal-tab]'));
    const currentIndex = tabs.indexOf(event.target);
    if (currentIndex === -1) return;

    let nextIndex = -1;
    if (event.key === 'ArrowRight') {
        nextIndex = (currentIndex + 1) % tabs.length;
    } else if (event.key === 'ArrowLeft') {
        nextIndex = (currentIndex - 1 + tabs.length) % tabs.length;
    } else if (event.key === 'Home') {
        nextIndex = 0;
    } else if (event.key === 'End') {
        nextIndex = tabs.length - 1;
    }

    if (nextIndex !== -1) {
        event.preventDefault();
        const nextTab = tabs[nextIndex];
        nextTab.focus();
        selectLegalTab(nextTab.getAttribute('data-legal-tab'));
    }
}

function initLegalModal() {
    if (initialized) return;
    initialized = true;

    // Event delegation on document for all [data-legal-open] buttons
    document.addEventListener('click', (event) => {
        const trigger = event.target instanceof Element
            ? event.target.closest('[data-legal-open]')
            : null;
        if (!trigger) return;

        event.preventDefault();
        const docKey = trigger.getAttribute('data-legal-open');
        openLegalDialog(docKey, trigger);
    });

    const dialog = document.getElementById('legalComplianceDialog');
    const closeBtn = document.getElementById('btnCloseLegalDialog');
    const tabsContainer = document.getElementById('legalDocTabs');
    const copyBtn = document.getElementById('btnCopyLegalDoc');

    if (closeBtn) {
        closeBtn.addEventListener('click', () => {
            closeLegalDialog();
        });
    }

    if (dialog) {
        // Backdrop click: outer dialog has padding: 0 so clicking backdrop hits dialog directly
        dialog.addEventListener('click', (event) => {
            if (event.target === dialog) {
                closeLegalDialog();
            }
        });

        dialog.addEventListener('keydown', (event) => {
            if (event.key === 'Escape') {
                closeLegalDialog();
            }
        });

        dialog.addEventListener('close', () => {
            if (lastTriggerEl && typeof lastTriggerEl.focus === 'function' && document.contains(lastTriggerEl)) {
                lastTriggerEl.focus();
            }
            lastTriggerEl = null;
        });
    }

    if (tabsContainer) {
        tabsContainer.addEventListener('click', (event) => {
            const tabBtn = event.target instanceof Element
                ? event.target.closest('[data-legal-tab]')
                : null;
            if (!tabBtn) return;

            selectLegalTab(tabBtn.getAttribute('data-legal-tab'));
        });

        tabsContainer.addEventListener('keydown', handleTabKeydown);
    }

    if (copyBtn) {
        copyBtn.addEventListener('click', () => {
            handleCopyDocument();
        });
    }

    // Hydrate owner & compliance metadata once on load
    fetchLegalInfo();
}

if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initLegalModal, { once: true });
} else {
    initLegalModal();
}
