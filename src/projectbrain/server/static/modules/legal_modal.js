/**
 * ProjectBrain GES — Ownership, Software License & Vietnam Security Compliance Modal
 *
 * Self-initializing ES module (Air-Gap offline, zero inline handlers, DOM built via createElement + textContent).
 * Backed by GET /legal/info, GET /legal/seal, and GET /legal/document/{doc_key}.
 */

const LEGAL_INFO_ENDPOINT = '/legal/info';
const LEGAL_SEAL_ENDPOINT = '/legal/seal';
const LEGAL_DOC_ENDPOINT_PREFIX = '/legal/document/';
const AUTHORITATIVE_OWNER = 'LÊ QUYẾT CHIẾN';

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
    odc_local_only: 'Air-Gap Local ODC',
    dlp_secret_redaction: 'DLP chặn secret',
    dlp_enabled: 'DLP chặn secret',
    gateway_block_secrets: 'DLP chặn secret',
    secret_redaction: 'DLP chặn secret',
    audit_metadata_only: 'Audit metadata-only',
    metadata_only_audit: 'Audit metadata-only',
    workspace_jail: 'Workspace Jail',
    workspace_jail_enabled: 'Workspace Jail',
    workspace_isolation: 'Workspace Jail',
    airgap_zero_cdn: 'Zero-CDN Air-Gap',
};

let initialized = false;
let legalInfoCache = null;
let legalInfoPromise = null;
let legalSealCache = null;
let legalSealPromise = null;
let sealReverifyInFlight = false;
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

function toNonNegativeInt(value, fallbackList) {
    if (typeof value === 'number' && Number.isFinite(value) && value >= 0) {
        return Math.floor(value);
    }
    if (typeof value === 'string' && value.trim() !== '') {
        const parsed = Number(value);
        if (Number.isFinite(parsed) && parsed >= 0) {
            return Math.floor(parsed);
        }
    }
    if (Array.isArray(fallbackList)) {
        return fallbackList.length;
    }
    return 0;
}

function shortFingerprint(raw, length = 16) {
    const clean = asNonEmptyString(raw);
    if (!clean) return '—';
    return clean.slice(0, length);
}

function extractSealObject(payload) {
    if (!payload || typeof payload !== 'object') return null;
    if (payload.seal && typeof payload.seal === 'object') {
        return payload.seal;
    }
    if (
        'verified' in payload
        || 'status' in payload
        || 'provenance_id' in payload
        || 'merkle_root' in payload
        || 'public_key_fingerprint' in payload
    ) {
        return payload;
    }
    return null;
}

function resolveAuthoritativeOwner(info, seal) {
    return (
        asNonEmptyString(
            info?.owner
            || seal?.owner
            || info?.copyright_owner
            || info?.copyright_holder
            || info?.author
        ) || AUTHORITATIVE_OWNER
    );
}

function updateOwnerLabels(info, seal) {
    const owner = resolveAuthoritativeOwner(info, seal);
    const years = asNonEmptyString(
        info?.copyright_year || info?.copyright_years || info?.years
    ) || '2025–2026';
    const licenseShort = asNonEmptyString(
        info?.license_short || info?.license_type || info?.license_name || info?.license
    ) || 'Bản quyền độc quyền';
    const jurisdiction = asNonEmptyString(
        info?.jurisdiction || info?.governing_law || info?.country
    ) || 'Cộng hòa Xã hội Chủ nghĩa Việt Nam';
    const isVerified = Boolean(seal && seal.verified === true);

    const loginOwnerEl = document.getElementById('loginLegalOwnerText');
    if (loginOwnerEl) {
        loginOwnerEl.textContent = isVerified
            ? `© ${years} ${owner} · ${licenseShort} · Ed25519 đã xác thực`
            : `© ${years} ${owner} · ${licenseShort}`;
    }

    const sidebarLabelEl = document.getElementById('sidebarLegalLabel');
    if (sidebarLabelEl) {
        sidebarLabelEl.textContent = isVerified
            ? `© ${owner} · Bảo mật VN · Đã xác thực`
            : `© ${owner} · Bảo mật VN`;
    }

    const sidebarBtnEl = document.getElementById('btnOpenLegalModal');
    if (sidebarBtnEl) {
        sidebarBtnEl.setAttribute(
            'title',
            isVerified
                ? `Giấy phép bản quyền (${owner}) · Chữ ký nguồn Ed25519: ĐÃ XÁC THỰC`
                : `Giấy phép bản quyền (${owner}) & Tuân thủ Bảo mật Việt Nam`
        );
    }

    const subtitleEl = document.getElementById('legalDialogSubtitle');
    if (subtitleEl) {
        subtitleEl.textContent = `Chủ sở hữu: ${owner} · Phạm vi pháp lý: ${jurisdiction}`;
    }
}

function buildSealBanner(seal, options = {}) {
    const { isChecking = false, fetchFailed = false, envOverrideBlockedFallback = false } = options;
    const status = asNonEmptyString(seal?.status).toUpperCase();
    const isVerified = Boolean(seal && seal.verified === true);
    const isTampered = Boolean(seal && !isVerified && status === 'TAMPERED');
    const isUnsigned = Boolean(seal && !isVerified && status === 'UNSIGNED');
    const isOtherFailure = Boolean(seal && !isVerified && !isTampered && !isUnsigned);

    const banner = document.createElement('div');
    banner.setAttribute('data-legal-seal-banner', 'true');

    let stateClass = 'is-unsigned';
    let roleValue = 'status';
    let iconClass = 'fa-solid fa-circle-exclamation legal-seal-icon';
    let headlineText = 'Đang kiểm tra chữ ký nguồn Ed25519…';
    let metaText = '';
    let metaTitle = '';

    const provenanceId = asNonEmptyString(seal?.provenance_id) || '—';
    const fullMerkle = asNonEmptyString(seal?.merkle_root);
    const fullPubKey = asNonEmptyString(seal?.public_key_fingerprint);
    const merkleShort = shortFingerprint(fullMerkle, 16);
    const pubKeyShort = shortFingerprint(fullPubKey, 16);
    const sealedFileCount = toNonNegativeInt(
        seal?.sealed_file_count ?? seal?.file_count ?? seal?.files_sealed,
        null
    );
    const mismatchedCount = toNonNegativeInt(
        seal?.mismatched_count,
        seal?.mismatched_files || seal?.modified_files
    );
    const missingCount = toNonNegativeInt(
        seal?.missing_count,
        seal?.missing_files
    );

    if (isVerified) {
        stateClass = 'is-verified';
        roleValue = 'status';
        iconClass = 'fa-solid fa-shield-halved legal-seal-icon';
        headlineText = 'Chữ ký nguồn Ed25519: ĐÃ XÁC THỰC · Bản quyền khóa cứng trong mã nguồn';
        metaText = `Mã nguồn gốc (Provenance): ${provenanceId} · Merkle: ${merkleShort} · Khóa công khai: ${pubKeyShort} · ${sealedFileCount} tệp được niêm phong`;
        if (fullMerkle || fullPubKey) {
            metaTitle = `Provenance: ${provenanceId} | Merkle: ${fullMerkle || '—'} | Public Key: ${fullPubKey || '—'}`;
        }
    } else if (isTampered) {
        stateClass = 'is-tampered';
        roleValue = 'alert';
        iconClass = 'fa-solid fa-triangle-exclamation legal-seal-icon';
        headlineText = `CẢNH BÁO TOÀN VẸN: Phát hiện chỉnh sửa trái phép mã nguồn hoặc giấy phép (${mismatchedCount} tệp thay đổi, ${missingCount} tệp thiếu)!`;
        if (provenanceId !== '—' || fullMerkle || fullPubKey) {
            metaText = `Mã nguồn gốc (Provenance): ${provenanceId} · Merkle: ${merkleShort} · Khóa công khai: ${pubKeyShort}`;
        }
    } else if (isUnsigned) {
        stateClass = 'is-unsigned';
        roleValue = 'status';
        iconClass = 'fa-solid fa-circle-exclamation legal-seal-icon';
        headlineText = 'Chưa ký niêm phong mã nguồn (UNSIGNED) — chạy scripts/stamp_and_sign_source.py --sign.';
        if (provenanceId !== '—' || sealedFileCount > 0) {
            metaText = `Mã nguồn gốc (Provenance): ${provenanceId} · ${sealedFileCount} tệp trong danh mục niêm phong`;
        }
    } else if (isOtherFailure) {
        stateClass = 'is-tampered';
        roleValue = 'alert';
        iconClass = 'fa-solid fa-triangle-exclamation legal-seal-icon';
        const reason = asNonEmptyString(seal?.error || seal?.reason || status) || 'UNKNOWN';
        headlineText = `CẢNH BÁO TOÀN VẸN: Xác thực chữ ký nguồn Ed25519 không đạt (${reason})!`;
    } else if (fetchFailed) {
        stateClass = 'is-unsigned';
        roleValue = 'status';
        iconClass = 'fa-solid fa-circle-exclamation legal-seal-icon';
        headlineText = 'Không thể truy xuất trạng thái chữ ký nguồn Ed25519 — nhấn "Kiểm tra lại chữ ký" để thử lại.';
    }

    banner.className = `legal-seal-banner ${stateClass}`;
    banner.setAttribute('role', roleValue);

    const header = document.createElement('div');
    header.className = 'legal-seal-header';

    const titleRow = document.createElement('div');
    titleRow.className = 'legal-seal-title-row';

    const icon = document.createElement('i');
    icon.className = iconClass;
    icon.setAttribute('aria-hidden', 'true');

    const titleSpan = document.createElement('span');
    titleSpan.className = 'legal-seal-title';
    titleSpan.textContent = headlineText;

    titleRow.appendChild(icon);
    titleRow.appendChild(titleSpan);

    const reverifyBtn = document.createElement('button');
    reverifyBtn.type = 'button';
    reverifyBtn.className = 'legal-seal-reverify-btn';
    reverifyBtn.setAttribute('data-legal-reverify', 'true');
    reverifyBtn.disabled = Boolean(isChecking);

    const btnIcon = document.createElement('i');
    btnIcon.className = 'fa-solid fa-rotate';
    btnIcon.setAttribute('aria-hidden', 'true');

    const btnText = document.createElement('span');
    btnText.textContent = isChecking ? 'Đang kiểm tra…' : 'Kiểm tra lại chữ ký';

    reverifyBtn.appendChild(btnIcon);
    reverifyBtn.appendChild(btnText);

    header.appendChild(titleRow);
    header.appendChild(reverifyBtn);
    banner.appendChild(header);

    if (metaText) {
        const metaEl = document.createElement('div');
        metaEl.className = 'legal-seal-meta';
        metaEl.textContent = metaText;
        if (metaTitle) {
            metaEl.setAttribute('title', metaTitle);
        }
        banner.appendChild(metaEl);
    }

    const envOverrideBlocked = Boolean(
        seal?.env_override_blocked === true || envOverrideBlockedFallback === true
    );
    if (envOverrideBlocked) {
        const chipsRow = document.createElement('div');
        chipsRow.className = 'legal-seal-chips';

        const chip = document.createElement('span');
        chip.className = 'legal-seal-chip is-warning';

        const chipIcon = document.createElement('i');
        chipIcon.className = 'fa-solid fa-lock';
        chipIcon.setAttribute('aria-hidden', 'true');

        const chipText = document.createElement('span');
        chipText.textContent = 'Đã chặn nỗ lực ghi đè chủ sở hữu qua .env';

        chip.appendChild(chipIcon);
        chip.appendChild(chipText);
        chipsRow.appendChild(chip);
        banner.appendChild(chipsRow);
    }

    return banner;
}

function mountSealBanner(summaryEl, seal, options = {}) {
    if (!summaryEl) return null;
    const banner = buildSealBanner(seal, {
        ...options,
        envOverrideBlockedFallback: Boolean(legalInfoCache?.env_override_blocked === true),
    });
    const existing = summaryEl.querySelector('[data-legal-seal-banner="true"]');
    if (existing) {
        summaryEl.replaceChild(banner, existing);
    } else {
        summaryEl.insertBefore(banner, summaryEl.firstChild);
    }
    return banner;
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

function hydrateLegalInfo(info, sealOverride = undefined) {
    if (!info || typeof info !== 'object') return;

    const seal = sealOverride !== undefined
        ? sealOverride
        : (extractSealObject(info.seal) || legalSealCache);

    const owner = resolveAuthoritativeOwner(info, seal);
    const licenseShort = asNonEmptyString(
        info.license_short || info.license_type || info.license_name || info.license
    ) || 'Bản quyền độc quyền';
    const jurisdiction = asNonEmptyString(
        info.jurisdiction || info.governing_law || info.country
    ) || 'Cộng hòa Xã hội Chủ nghĩa Việt Nam';

    updateOwnerLabels(info, seal);

    const summaryEl = document.getElementById('legalMetaSummary');
    if (!summaryEl) return;

    clearElement(summaryEl);

    mountSealBanner(summaryEl, seal, {
        isChecking: !seal && Boolean(legalSealPromise),
    });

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

async function fetchLegalSeal({ force = false } = {}) {
    if (!force && legalSealCache) return legalSealCache;
    if (!force && legalSealPromise) return legalSealPromise;

    const request = (async () => {
        try {
            const resp = await fetch(LEGAL_SEAL_ENDPOINT, {
                method: 'GET',
                headers: { Accept: 'application/json' },
                credentials: 'same-origin',
                cache: 'no-store',
            });
            if (!resp.ok) {
                const summaryEl = document.getElementById('legalMetaSummary');
                mountSealBanner(summaryEl, legalSealCache, {
                    isChecking: false,
                    fetchFailed: !legalSealCache,
                });
                return null;
            }
            const payload = await resp.json();
            const seal = extractSealObject(payload);
            if (seal) {
                legalSealCache = seal;
                if (legalInfoCache && typeof legalInfoCache === 'object') {
                    legalInfoCache.seal = seal;
                }
                updateOwnerLabels(legalInfoCache, seal);
                const summaryEl = document.getElementById('legalMetaSummary');
                mountSealBanner(summaryEl, seal, {
                    isChecking: false,
                    fetchFailed: false,
                });
                return seal;
            }
            const summaryEl = document.getElementById('legalMetaSummary');
            mountSealBanner(summaryEl, legalSealCache, {
                isChecking: false,
                fetchFailed: !legalSealCache,
            });
            return null;
        } catch (_) {
            const summaryEl = document.getElementById('legalMetaSummary');
            mountSealBanner(summaryEl, legalSealCache, {
                isChecking: false,
                fetchFailed: !legalSealCache,
            });
            return null;
        } finally {
            if (legalSealPromise === request) {
                legalSealPromise = null;
            }
        }
    })();

    legalSealPromise = request;
    return request;
}

async function handleReverifySeal() {
    if (sealReverifyInFlight) return;
    sealReverifyInFlight = true;

    const summaryEl = document.getElementById('legalMetaSummary');
    const hadFocusOnReverify = Boolean(
        document.activeElement instanceof Element
        && document.activeElement.closest('[data-legal-reverify="true"]')
    );

    mountSealBanner(summaryEl, legalSealCache, {
        isChecking: true,
        fetchFailed: false,
    });

    try {
        await fetchLegalSeal({ force: true });
    } finally {
        sealReverifyInFlight = false;
        if (hadFocusOnReverify && summaryEl) {
            const nextBtn = summaryEl.querySelector('[data-legal-reverify="true"]');
            if (nextBtn && typeof nextBtn.focus === 'function') {
                nextBtn.focus();
            }
        }
    }
}

async function fetchLegalInfo() {
    if (legalInfoCache) {
        if (!legalSealCache) {
            fetchLegalSeal({ force: false });
        }
        return legalInfoCache;
    }
    if (legalInfoPromise) return legalInfoPromise;

    legalInfoPromise = (async () => {
        try {
            const resp = await fetch(LEGAL_INFO_ENDPOINT, {
                method: 'GET',
                headers: { Accept: 'application/json' },
                credentials: 'same-origin',
            });
            if (!resp.ok) {
                fetchLegalSeal({ force: false });
                return null;
            }
            const data = await resp.json();
            if (data && typeof data === 'object') {
                legalInfoCache = data;
                const infoSeal = extractSealObject(data.seal);
                if (infoSeal) {
                    legalSealCache = infoSeal;
                    hydrateLegalInfo(data, infoSeal);
                } else {
                    hydrateLegalInfo(data, legalSealCache);
                    fetchLegalSeal({ force: false });
                }
                return data;
            }
            return null;
        } catch (_) {
            fetchLegalSeal({ force: false });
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
    const summaryEl = document.getElementById('legalMetaSummary');

    if (summaryEl) {
        summaryEl.addEventListener('click', (event) => {
            const reverifyBtn = event.target instanceof Element
                ? event.target.closest('[data-legal-reverify="true"]')
                : null;
            if (!reverifyBtn) return;

            event.preventDefault();
            handleReverifySeal();
        });
    }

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
