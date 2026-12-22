/**
 * ProjectBrain v3.2 — In-App Help Guide Drawer & Overview Quick Start Controller
 *
 * Self-initializing ES module (requires no edits to `app.js`).
 * Responsibilities:
 * - Binds `#btnOpenHelpGuide`, `[data-open-help-guide]`, and `?` global shortcut.
 * - Renders accessible `<dialog id="pbHelpGuideDialog" class="pb-help-drawer">` with 4 tabs:
 *   1. Bắt đầu nhanh (5 phút)
 *   2. Theo Vai trò (PM / BA / QC / Dev)
 *   3. Local AI (Ollama) & Silent RAG
 *   4. FAQ & Xử lý lỗi nhanh
 * - Manages Overview `#pbQuickStartCard` collapse persistence in `localStorage` and
 *   keeps the `graphify-sync` CLI snippet synchronized with the active project/branch.
 */

import { PBWorkbench } from './workbench_bridge.js';

const DIALOG_ID = 'pbHelpGuideDialog';
const QUICK_START_CARD_ID = 'pbQuickStartCard';
const QUICK_START_STORAGE_KEY = 'pb_overview_quickstart_collapsed';

const TABS = [
    { id: 'quickstart', label: 'Bắt đầu nhanh', icon: 'fa-rocket' },
    { id: 'roles', label: 'Theo vai trò (PM/BA/QC)', icon: 'fa-users-gear' },
    { id: 'ai', label: 'AI & Silent RAG', icon: 'fa-microchip' },
    { id: 'faq', label: 'FAQ & Xử lý lỗi', icon: 'fa-circle-question' }
];

const esc = (val) => PBWorkbench.escapeHTML(val);

let initialized = false;
let activeTabId = 'quickstart';

function readSafeStorage(key) {
    try {
        return window.localStorage.getItem(key);
    } catch (_) {
        return null;
    }
}

function writeSafeStorage(key, val) {
    try {
        window.localStorage.setItem(key, String(val));
    } catch (_) {
        // Ignore storage quota or private mode restrictions
    }
}

function isLoginGateVisible() {
    const loginScreen = document.getElementById('loginScreen');
    if (!loginScreen) return false;
    try {
        return window.getComputedStyle(loginScreen).display !== 'none';
    } catch (_) {
        return loginScreen.style.display !== 'none';
    }
}

function isEditableElement(el) {
    if (!el) return false;
    const tag = el.tagName;
    return (
        tag === 'INPUT' ||
        tag === 'TEXTAREA' ||
        tag === 'SELECT' ||
        Boolean(el.isContentEditable)
    );
}

function buildSyncCommand(ctx) {
    const projectId = String(ctx?.projectId || 'default').trim() || 'default';
    const rawBranch = String(ctx?.branch || 'main').trim();
    const branch = (!rawBranch || rawBranch === '%') ? 'main' : rawBranch;
    const safeProj = /[^a-zA-Z0-9._/-]/.test(projectId) ? `"${projectId.replace(/"/g, '\\"')}"` : projectId;
    const safeBranch = /[^a-zA-Z0-9._/-]/.test(branch) ? `"${branch.replace(/"/g, '\\"')}"` : branch;
    return `graphify-sync ${safeProj} . --branch ${safeBranch}`;
}

function syncQuickStartCliCommand(ctxInput = null) {
    const cmdEl = document.getElementById('quickStartSyncCmd');
    if (!cmdEl) return;
    const ctx = ctxInput || PBWorkbench.getContext();
    cmdEl.textContent = buildSyncCommand(ctx);
}

function updateQuickStartToggleLabel(detailsEl) {
    const labelEl = document.getElementById('pbQuickStartToggleText');
    if (!labelEl || !detailsEl) return;
    labelEl.textContent = detailsEl.open ? 'Thu gọn' : 'Mở hướng dẫn';
}

function initOverviewQuickStart() {
    const detailsEl = document.getElementById(QUICK_START_CARD_ID);
    if (detailsEl && !detailsEl.dataset.pbQuickStartBound) {
        detailsEl.dataset.pbQuickStartBound = 'true';
        const savedCollapsed = readSafeStorage(QUICK_START_STORAGE_KEY) === 'true';
        detailsEl.open = !savedCollapsed;
        updateQuickStartToggleLabel(detailsEl);

        detailsEl.addEventListener('toggle', () => {
            writeSafeStorage(QUICK_START_STORAGE_KEY, detailsEl.open ? 'false' : 'true');
            updateQuickStartToggleLabel(detailsEl);
        });
    }

    syncQuickStartCliCommand();
    PBWorkbench.subscribeContext((nextCtx) => {
        syncQuickStartCliCommand(nextCtx);
        const dialog = document.getElementById(DIALOG_ID);
        if (dialog?.open && activeTabId === 'quickstart') {
            renderDrawerBody(dialog);
        }
    });
}

function jumpToRoute(routePath) {
    if (!routePath) return;
    const dialog = document.getElementById(DIALOG_ID);
    if (dialog?.open) {
        dialog.close('navigate');
    }

    if (typeof PBWorkbench.navigateTo === 'function') {
        PBWorkbench.navigateTo(routePath);
        return;
    }

    const basePath = String(routePath).split('?')[0];
    const fallbackLink = document.querySelector(`[data-route="${CSS.escape(basePath)}"]`);
    if (fallbackLink) {
        fallbackLink.click();
    }
}

function openNewProjectDialogSafe() {
    const helpDialog = document.getElementById(DIALOG_ID);
    if (helpDialog?.open) {
        helpDialog.close('action');
    }
    const acct = PBWorkbench.getAccount();
    if (acct && (acct.role === 'reader' || PBWorkbench.isPortalOnly())) {
        PBWorkbench.showToast('Tài khoản chỉ đọc (Reader/Client) không có quyền tạo dự án mới.', 'warning');
        return;
    }
    const dialog = document.getElementById('newProjectDialog');
    if (dialog) {
        if (!dialog.open) {
            dialog.returnValue = '';
            dialog.showModal();
        }
        const idInput = document.getElementById('dialogProjectId');
        if (idInput) requestAnimationFrame(() => idInput.focus());
        return;
    }
    const addBtn = document.getElementById('btnAddProject');
    if (addBtn) addBtn.click();
}

async function fallbackCopyText(text, containerEl = null) {
    const str = String(text ?? '');
    if (window.isSecureContext && navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
        try {
            await navigator.clipboard.writeText(str);
            return true;
        } catch (_) { /* fall through */ }
    }
    const host = (containerEl && containerEl.isConnected ? containerEl : null)
        || document.querySelector('dialog[open]')
        || document.body;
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
        return document.execCommand('copy');
    } catch (_) {
        return false;
    } finally {
        ta.remove();
        if (prevFocus && typeof prevFocus.focus === 'function' && prevFocus.isConnected) {
            try { prevFocus.focus({ preventScroll: true }); } catch (_) {}
        }
    }
}

async function copyTextWithFeedback(text, btnEl) {
    if (!text) return;
    const containerEl = btnEl?.closest?.('dialog') || null;
    const ok = typeof window.PBWorkbench?.copyText === 'function'
        ? await window.PBWorkbench.copyText(text, containerEl)
        : await fallbackCopyText(text, containerEl);
    if (ok) {
        if (btnEl) {
            const labelSpan = btnEl.querySelector('span');
            const prevText = labelSpan ? labelSpan.textContent : '';
            if (labelSpan) labelSpan.textContent = 'Đã chép';
            setTimeout(() => {
                if (labelSpan) labelSpan.textContent = prevText || 'Copy';
            }, 1500);
        }
        PBWorkbench.showToast('Đã sao chép lệnh CLI vào clipboard.', 'success', 2200);
    } else {
        PBWorkbench.showToast('Không thể sao chép tự động: Clipboard bị chặn', 'warning');
    }
}

function renderTabQuickStart() {
    const ctx = PBWorkbench.getContext();
    const syncCmd = buildSyncCommand(ctx);
    return `
        <p class="pb-help-lead">
            Hoàn thành 4 bước dưới đây trong khoảng 5 phút để biến mã nguồn và tài liệu phân tán thành không gian tri thức thống nhất — <strong>hoàn toàn không cần build hay chạy source code</strong>.
        </p>
        <div class="pb-help-steps">
            <article class="pb-help-step-card">
                <h3><span class="pb-step-num mono-num">01</span> Chọn hoặc tạo Dự án (Project Isolation)</h3>
                <p>Mỗi dự án có không gian dữ liệu, branch schema và bộ quyền riêng. Bạn có thể chọn nhanh ở thanh trên cùng hoặc tạo Project mới.</p>
                <div class="pb-help-card-actions">
                    <button type="button" class="btn btn-primary btn-sm" data-help-open-project="true">
                        <i class="fa-solid fa-plus" aria-hidden="true"></i> Tạo Dự án mới
                    </button>
                    <button type="button" class="btn btn-secondary btn-sm" data-help-route="/app/workspace/projects">
                        <i class="fa-solid fa-folder-tree" aria-hidden="true"></i> Quản lý Dự án &amp; DB
                    </button>
                </div>
            </article>

            <article class="pb-help-step-card">
                <h3><span class="pb-step-num mono-num">02</span> Nạp mã nguồn bằng CodeGraph AST (Không cần chạy code)</h3>
                <p>ProjectBrain dùng Tree-sitter phân tích cú pháp tĩnh (AST) để trích xuất hàm, lớp, API endpoint và phụ thuộc mà không thực thi code hay tốn LLM token.</p>
                <div class="pb-cli-hint-row">
                    <code id="helpDrawerSyncCmd" class="code-font">${esc(syncCmd)}</code>
                    <button type="button" class="btn btn-secondary btn-xs" data-copy-target="helpDrawerSyncCmd">
                        <i class="fa-regular fa-copy" aria-hidden="true"></i> <span>Copy</span>
                    </button>
                </div>
                <div class="pb-help-card-actions">
                    <button type="button" class="btn btn-secondary btn-sm" data-help-route="/app/kb">
                        <i class="fa-solid fa-book-atlas" aria-hidden="true"></i> Mở Unified KB &amp; Build
                    </button>
                    <button type="button" class="btn btn-secondary btn-sm" data-help-route="/app/graph/explorer">
                        <i class="fa-solid fa-circle-nodes" aria-hidden="true"></i> Graph Explorer
                    </button>
                </div>
            </article>

            <article class="pb-help-step-card">
                <h3><span class="pb-step-num mono-num">03</span> Nạp &amp; Tick chọn tài liệu vào Document Hub (Silent RAG)</h3>
                <p>Hỗ trợ <strong>2 hình thức</strong> qua nút <strong>Nạp RAG (File / Folder)</strong>: (1) <strong>Upload trực tiếp</strong> nhiều file, <code>.zip</code> hoặc cả thư mục từ máy; hoặc (2) <strong>Chỉ định Folder có sẵn</strong> trên server, bấm <strong>Quét thư mục</strong> rồi <strong>tick chọn từng file</strong> cần phân tách tạo RAG.</p>
                <div class="pb-help-card-actions">
                    <button type="button" class="btn btn-secondary btn-sm" data-help-route="/app/docs">
                        <i class="fa-solid fa-file-lines" aria-hidden="true"></i> Mở Document Hub
                    </button>
                    <button type="button" class="btn btn-secondary btn-sm" data-help-route="/app/kb">
                        <i class="fa-solid fa-list-check" aria-hidden="true"></i> Quét Folder từ Unified KB
                    </button>
                </div>
            </article>

            <article class="pb-help-step-card">
                <h3><span class="pb-step-num mono-num">04</span> Hỏi đáp Copilot, quét Điểm mù &amp; tạo đặc tả nháp</h3>
                <p>Dùng Workspace Copilot để hỏi đáp bám sát code + tài liệu kèm trích dẫn, hoặc vào Unified KB để phát hiện các module code chưa có tài liệu và sinh nháp 1-click.</p>
                <div class="pb-help-card-actions">
                    <button type="button" class="btn btn-secondary btn-sm" data-help-route="/app/copilot">
                        <i class="fa-solid fa-wand-magic-sparkles" aria-hidden="true"></i> Workspace Copilot
                    </button>
                    <button type="button" class="btn btn-secondary btn-sm" data-help-route="/app/kb">
                        <i class="fa-solid fa-eye-slash" aria-hidden="true"></i> Quét Điểm mù KB
                    </button>
                </div>
            </article>
        </div>
    `;
}

function renderTabRoles() {
    return `
        <p class="pb-help-lead">
            Mỗi vai trò có luồng làm việc chuyên biệt trên cùng một nền tảng tri thức Code + Document. Bấm vào tên màn hình để mở nhanh:
        </p>
        <div class="table-wrapper">
            <table class="data-table pb-help-table">
                <thead>
                    <tr>
                        <th>Vai trò</th>
                        <th>Màn hình chính</th>
                        <th>Thao tác tiêu biểu</th>
                    </tr>
                </thead>
                <tbody>
                    <tr>
                        <td><strong>PM / Delivery</strong></td>
                        <td>
                            <div class="pb-help-card-actions">
                                <button type="button" class="btn btn-secondary btn-xs" data-help-route="/app/copilot">Workspace Copilot</button>
                                <button type="button" class="btn btn-secondary btn-xs" data-help-route="/app/pm/release-hub">PM Release Hub</button>
                            </div>
                        </td>
                        <td>Đặt câu hỏi tổng hợp tiến độ, kiểm tra cổng phát hành P0–P3 (Release Gate), cấp waiver có đồng ký duyệt, xuất Release Notes &amp; gói Office.</td>
                    </tr>
                    <tr>
                        <td><strong>Business Analyst (BA)</strong></td>
                        <td>
                            <div class="pb-help-card-actions">
                                <button type="button" class="btn btn-secondary btn-xs" data-help-route="/app/ba/workspace">BA Workspace</button>
                                <button type="button" class="btn btn-secondary btn-xs" data-help-route="/app/ba/rtm">RTM Matrix</button>
                                <button type="button" class="btn btn-secondary btn-xs" data-help-route="/app/ba/spec-studio">Spec Studio</button>
                            </div>
                        </td>
                        <td>Quản lý yêu cầu &amp; tiêu chí chấp nhận Gherkin, theo dõi ma trận truy vết RTM (Spec &harr; Code &harr; Test), soạn thảo BRD/SRS/API Contract theo mẫu.</td>
                    </tr>
                    <tr>
                        <td><strong>QC / QA</strong></td>
                        <td>
                            <div class="pb-help-card-actions">
                                <button type="button" class="btn btn-secondary btn-xs" data-help-route="/app/qa/workbench">QC Workbench</button>
                                <button type="button" class="btn btn-secondary btn-xs" data-help-route="/app/qa/uat">UAT Cycles</button>
                                <button type="button" class="btn btn-secondary btn-xs" data-help-route="/app/qa/rca">RCA Triage</button>
                            </div>
                        </td>
                        <td>Sinh ca kiểm thử theo diff nhánh/tài liệu, chạy chu kỳ UAT &amp; nhân bản hồi quy, điều tra nguyên nhân gốc (RCA) khi có lỗi.</td>
                    </tr>
                    <tr>
                        <td><strong>Developer / Tech Lead</strong></td>
                        <td>
                            <div class="pb-help-card-actions">
                                <button type="button" class="btn btn-secondary btn-xs" data-help-route="/app/kb">Unified KB &amp; Trace</button>
                                <button type="button" class="btn btn-secondary btn-xs" data-help-route="/app/graph/explorer">Graph Explorer</button>
                                <button type="button" class="btn btn-secondary btn-xs" data-help-route="/app/docs?view=approvals">Approval Queue</button>
                            </div>
                        </td>
                        <td>Quét module Điểm mù &amp; tạo đặc tả nháp từ AST, truy vết 2 chiều Symbol &harr; Doc, xem Branch Diff, và phê duyệt kiến trúc/ADR.</td>
                    </tr>
                    <tr>
                        <td><strong>Client / Stakeholder</strong></td>
                        <td>
                            <div class="pb-help-card-actions">
                                <button type="button" class="btn btn-secondary btn-xs" data-help-route="/app/portal">Client Portal</button>
                            </div>
                        </td>
                        <td>Xem các tài liệu đã được phê duyệt phát hành (<code>client_visible</code>), tải Release Pack và ký xác nhận UAT.</td>
                    </tr>
                </tbody>
            </table>
        </div>
    `;
}

function renderTabAiAndRag() {
    return `
        <p class="pb-help-lead">
            ProjectBrain kết hợp <strong>CodeGraph (AST tĩnh)</strong> và <strong>Silent RAG</strong> để đảm bảo câu trả lời có căn cứ thực tế và hoạt động ổn định cả khi chạy AI cục bộ với Ollama.
        </p>
        <div class="pb-help-steps">
            <section class="pb-help-card">
                <h3><i class="fa-solid fa-diagram-project" aria-hidden="true"></i> CodeGraph AST vs. Silent RAG</h3>
                <ul>
                    <li><strong>CodeGraph AST:</strong> Đọc cấu trúc mã nguồn (hàm, class, call edges, endpoint) bằng Tree-sitter. Không chạy code, không làm rò rỉ dữ liệu ra ngoài khi trích xuất.</li>
                    <li><strong>Silent RAG:</strong> Khi tải tài liệu lên Document Hub, hệ thống tự động phân mảnh theo mục lục (units) và lập chỉ mục vector ngầm. Bạn chỉ cần lọc Focus Scope trên thanh header nếu muốn AI tập trung vào một bộ tài liệu cụ thể.</li>
                </ul>
            </section>

            <section class="pb-help-card">
                <h3><i class="fa-solid fa-wave-square" aria-hidden="true"></i> Streaming SSE, Tự nối tiếp &amp; Lưu bản nháp dở dang</h3>
                <p>Tại <strong>Workspace Copilot</strong>, câu trả lời được stream theo thời gian thực qua SSE. Nếu nội dung dài chạm ngưỡng token/lượt, hệ thống <strong>tự động nối tiếp</strong> nhiều chặng (badge <code>Nối tiếp xN</code>).</p>
                <p>Khi bấm <strong>Dừng tạo</strong> hoặc gặp lỗi giữa chừng (nếu bật lưu Document Hub), phần đã viết được tự động lưu nháp (<code>draft</code>). Bạn chỉ cần bấm <strong>Tiếp tục nối tiếp</strong> để viết tiếp mượt mà từ đoạn đang dừng.</p>
                <div class="pb-help-card-actions">
                    <button type="button" class="btn btn-secondary btn-sm" data-help-route="/app/copilot">
                        <i class="fa-solid fa-wand-magic-sparkles" aria-hidden="true"></i> Thử Workspace Copilot
                    </button>
                </div>
            </section>

            <section class="pb-help-card">
                <h3><i class="fa-solid fa-server" aria-hidden="true"></i> Cách bật / tắt &amp; kiểm tra Local AI (Ollama)</h3>
                <ul>
                    <li>Mở trang <strong>AI Gateway</strong> (<code>/app/admin/gateway</code>) để quản trị gateway nội bộ, model cục bộ (LM Studio / Ollama) và phân quyền MCP theo vai trò.</li>
                    <li>Bấm <strong>Test Connection</strong> để kiểm tra model đang chạy thực tế trước khi lưu.</li>
                    <li>Để chạy hoàn toàn offline hoặc tạm ngưng Cloud LLM, xóa khóa Gemini/OpenAI hoặc chọn cấu hình Ollama làm provider ưu tiên. Khi Ollama tắt, hệ thống vẫn tự động fallback sang chế độ tổng hợp ngoại tuyến an toàn (offline synthesis) cho tài liệu AST.</li>
                </ul>
                <div class="pb-help-card-actions">
                    <button type="button" class="btn btn-primary btn-sm" data-help-route="/app/admin/gateway">
                        <i class="fa-solid fa-server" aria-hidden="true"></i> Mở AI Gateway
                    </button>
                </div>
            </section>
        </div>
    `;
}

function renderTabFaq() {
    return `
        <p class="pb-help-lead">
            Tra cứu nhanh các tình huống thường gặp khi vận hành cục bộ hoặc phân quyền nhóm:
        </p>
        <div class="pb-help-steps">
            <details class="pb-help-faq-item" open>
                <summary>
                    <span>1. Báo lỗi Ollama Offline hoặc không kết nối được Local AI?</span>
                    <i class="fa-solid fa-chevron-down" aria-hidden="true"></i>
                </summary>
                <div class="pb-help-faq-answer">
                    <p>Kiểm tra dịch vụ Ollama trên máy bằng lệnh <code>ollama serve</code> và xác nhận model đã tải về bằng <code>ollama list</code>.</p>
                    <p>Sau đó vào <strong>AI Gateway</strong> (<code>/app/admin/gateway</code>) để kiểm tra kết nối máy chủ model cục bộ (mặc định Ollama <code>http://localhost:11434</code>). Lưu ý các chức năng AST, tìm kiếm từ khóa và tạo đặc tả nháp offline vẫn hoạt động ngay cả khi AI nội bộ offline.</p>
                    <div class="pb-help-card-actions">
                        <button type="button" class="btn btn-secondary btn-xs" data-help-route="/app/admin/gateway">Mở AI Gateway</button>
                    </div>
                </div>
            </details>

            <details class="pb-help-faq-item">
                <summary>
                    <span>2. Gặp lỗi quyền 403 (Forbidden) khi tạo tài liệu, phê duyệt hoặc quét KB?</span>
                    <i class="fa-solid fa-chevron-down" aria-hidden="true"></i>
                </summary>
                <div class="pb-help-faq-answer">
                    <p>Tài khoản có thể đang ở quyền <code>reader</code> (chỉ đọc), bị giới hạn <code>portal:only</code> (Client Portal), hoặc dự án đang bật Document ACL và tài liệu chưa nằm trong Working Set được cấp quyền.</p>
                    <p>Kiểm tra vai trò tại <strong>My Profile &amp; Keys</strong>, kiểm tra Working Set ở thanh trên cùng, hoặc liên hệ Admin/PM cập nhật quyền tại <strong>Đội ngũ &amp; Phân quyền</strong> (<code>/app/pm/team</code>). Chính sách xác thực toàn hệ thống nằm tại <strong>Bảo mật &amp; Audit</strong> (<code>/app/admin/audit</code>).</p>
                    <div class="pb-help-card-actions">
                        <button type="button" class="btn btn-secondary btn-xs" data-help-route="/app/settings/profile">Xem Profile</button>
                        <button type="button" class="btn btn-secondary btn-xs" data-help-route="/app/pm/team">Đội ngũ &amp; Phân quyền</button>
                        <button type="button" class="btn btn-secondary btn-xs" data-help-route="/app/admin/audit">Bảo mật &amp; Audit</button>
                    </div>
                </div>
            </details>

            <details class="pb-help-faq-item">
                <summary>
                    <span>3. Tải file PDF lớn hoặc PDF scan bị chậm / timeout?</span>
                    <i class="fa-solid fa-chevron-down" aria-hidden="true"></i>
                </summary>
                <div class="pb-help-faq-answer">
                    <p>Với PDF nhiều trang scan ảnh, hãy theo dõi trạng thái vận hành tại <strong>Trung tâm Điều hành</strong> hoặc chọn model Vision OCR phù hợp trong <strong>AI Gateway</strong>.</p>
                    <p>Mẹo thực tế: tách tài liệu quá dày theo từng module/chương khi tải lên <strong>Document Hub</strong> (<code>/app/docs</code>) để Silent RAG phân mảnh chính xác hơn và tránh vượt giới hạn kích thước phiên bản.</p>
                    <div class="pb-help-card-actions">
                        <button type="button" class="btn btn-secondary btn-xs" data-help-route="/app/docs">Mở Document Hub</button>
                        <button type="button" class="btn btn-secondary btn-xs" data-help-route="/app/overview">Xem Tổng quan</button>
                    </div>
                </div>
            </details>

            <details class="pb-help-faq-item">
                <summary>
                    <span>4. Làm sao xoay seed token mặc định (<code>pb_tok_admin</code>) và đặt mật khẩu?</span>
                    <i class="fa-solid fa-chevron-down" aria-hidden="true"></i>
                </summary>
                <div class="pb-help-faq-answer">
                    <p>Khi khởi tạo lần đầu, hệ thống có thể cảnh báo seed token mặc định ở trang Overview. Vào <strong>My Profile &amp; Keys</strong> (<code>/app/settings/profile</code>) để đặt mật khẩu đăng nhập mạnh và bấm xoay/tạo lại API token (PAT) mới trước khi chia sẻ cho đội ngũ.</p>
                    <div class="pb-help-card-actions">
                        <button type="button" class="btn btn-secondary btn-xs" data-help-route="/app/settings/profile">Mở Profile &amp; Keys</button>
                    </div>
                </div>
            </details>
        </div>
    `;
}

function renderDrawerBody(dialog) {
    const bodyEl = dialog.querySelector('#pbHelpGuideBody');
    if (!bodyEl) return;

    const tabs = dialog.querySelectorAll('.pb-help-tab');
    tabs.forEach((btn) => {
        const isSelected = btn.dataset.helpTab === activeTabId;
        btn.setAttribute('aria-selected', isSelected ? 'true' : 'false');
        btn.tabIndex = isSelected ? 0 : -1;
    });

    if (activeTabId === 'roles') {
        bodyEl.innerHTML = renderTabRoles();
    } else if (activeTabId === 'ai') {
        bodyEl.innerHTML = renderTabAiAndRag();
    } else if (activeTabId === 'faq') {
        bodyEl.innerHTML = renderTabFaq();
    } else {
        bodyEl.innerHTML = renderTabQuickStart();
    }
    bodyEl.scrollTop = 0;
}

function ensureDialogElement() {
    let dialog = document.getElementById(DIALOG_ID);
    if (dialog) return dialog;

    dialog = document.createElement('dialog');
    dialog.id = DIALOG_ID;
    dialog.className = 'pb-help-drawer';
    dialog.setAttribute('aria-labelledby', 'pbHelpGuideTitle');
    dialog.setAttribute('closedby', 'any');

    dialog.innerHTML = `
        <div class="pb-help-header">
            <div class="pb-help-header-copy">
                <h2 id="pbHelpGuideTitle">
                    <i class="fa-regular fa-circle-question" aria-hidden="true"></i>
                    <span>Hướng dẫn sử dụng ProjectBrain v3.2</span>
                </h2>
                <p>Tài liệu vận hành nhanh trong ứng dụng &middot; Nhấn <kbd class="kbd-chip">?</kbd> để mở/đóng bất kỳ lúc nào</p>
            </div>
            <button type="button" id="btnCloseHelpGuide" class="btn-icon-only" aria-label="Đóng hướng dẫn" title="Đóng (ESC)">
                <i class="fa-solid fa-xmark" aria-hidden="true"></i>
            </button>
        </div>
        <div class="pb-help-tabs" role="tablist" aria-label="Chuyên mục hướng dẫn">
            ${TABS.map((t, idx) => `
                <button
                    type="button"
                    role="tab"
                    id="pbHelpTabBtn-${esc(t.id)}"
                    class="pb-help-tab"
                    data-help-tab="${esc(t.id)}"
                    aria-selected="${t.id === activeTabId ? 'true' : 'false'}"
                    aria-controls="pbHelpGuideBody"
                    tabindex="${idx === 0 ? '0' : '-1'}"
                >
                    <i class="fa-solid ${esc(t.icon)}" aria-hidden="true"></i>
                    <span>${esc(t.label)}</span>
                </button>
            `).join('')}
        </div>
        <div id="pbHelpGuideBody" class="pb-help-body" role="tabpanel" tabindex="0"></div>
    `;

    document.body.appendChild(dialog);

    const closeBtn = dialog.querySelector('#btnCloseHelpGuide');
    if (closeBtn) {
        closeBtn.addEventListener('click', () => {
            if (dialog.open) dialog.close('close');
        });
    }

    // Light dismiss when clicking outside the drawer surface
    dialog.addEventListener('click', (e) => {
        if (e.target === dialog && dialog.open) {
            dialog.close('backdrop');
            return;
        }

        const tabBtn = e.target.closest('[data-help-tab]');
        if (tabBtn) {
            const nextTab = tabBtn.getAttribute('data-help-tab');
            if (nextTab && nextTab !== activeTabId) {
                activeTabId = nextTab;
                renderDrawerBody(dialog);
            }
            return;
        }

        const routeBtn = e.target.closest('[data-help-route]');
        if (routeBtn) {
            jumpToRoute(routeBtn.getAttribute('data-help-route'));
            return;
        }

        const projBtn = e.target.closest('[data-help-open-project]');
        if (projBtn) {
            openNewProjectDialogSafe();
            return;
        }

        const copyBtn = e.target.closest('[data-copy-target]');
        if (copyBtn) {
            const targetId = copyBtn.getAttribute('data-copy-target');
            const targetEl = targetId ? document.getElementById(targetId) : null;
            if (targetEl) {
                copyTextWithFeedback((targetEl.textContent || '').trim(), copyBtn);
            }
        }
    });

    const tabList = dialog.querySelector('.pb-help-tabs');
    if (tabList) {
        tabList.addEventListener('keydown', (e) => {
            const keys = ['ArrowLeft', 'ArrowRight', 'Home', 'End'];
            if (!keys.includes(e.key)) return;
            const tabBtns = Array.from(tabList.querySelectorAll('.pb-help-tab'));
            if (tabBtns.length === 0) return;
            const currentIdx = tabBtns.findIndex(b => b.dataset.helpTab === activeTabId);
            let nextIdx = currentIdx >= 0 ? currentIdx : 0;

            if (e.key === 'ArrowRight') nextIdx = (nextIdx + 1) % tabBtns.length;
            else if (e.key === 'ArrowLeft') nextIdx = (nextIdx - 1 + tabBtns.length) % tabBtns.length;
            else if (e.key === 'Home') nextIdx = 0;
            else if (e.key === 'End') nextIdx = tabBtns.length - 1;

            e.preventDefault();
            activeTabId = tabBtns[nextIdx].dataset.helpTab;
            renderDrawerBody(dialog);
            tabBtns[nextIdx].focus();
        });
    }

    renderDrawerBody(dialog);
    return dialog;
}

export function openHelpGuideDrawer(tabId = null) {
    if (tabId && TABS.some(t => t.id === tabId)) {
        activeTabId = tabId;
    }
    const dialog = ensureDialogElement();
    renderDrawerBody(dialog);
    if (!dialog.open) {
        dialog.showModal();
    }
    const activeTabBtn = dialog.querySelector(`.pb-help-tab[data-help-tab="${CSS.escape(activeTabId)}"]`);
    if (activeTabBtn) {
        requestAnimationFrame(() => activeTabBtn.focus());
    }
}

export function initHelpGuide() {
    if (initialized) return;
    initialized = true;

    initOverviewQuickStart();

    document.addEventListener('click', (e) => {
        const openTrigger = e.target.closest('#btnOpenHelpGuide, [data-open-help-guide]');
        if (openTrigger) {
            e.preventDefault();
            const requestedTab = openTrigger.getAttribute('data-help-tab') || null;
            openHelpGuideDrawer(requestedTab);
            return;
        }

        const newProjTrigger = e.target.closest('[data-open-new-project]');
        if (newProjTrigger && !newProjTrigger.closest(`#${DIALOG_ID}`)) {
            e.preventDefault();
            openNewProjectDialogSafe();
            return;
        }

        const copyTrigger = e.target.closest('[data-copy-target]');
        if (copyTrigger && !copyTrigger.closest(`#${DIALOG_ID}`)) {
            const targetId = copyTrigger.getAttribute('data-copy-target');
            const targetEl = targetId ? document.getElementById(targetId) : null;
            if (targetEl) {
                copyTextWithFeedback((targetEl.textContent || '').trim(), copyTrigger);
            }
        }
    });

    document.addEventListener('keydown', (e) => {
        if (e.key !== '?' || e.metaKey || e.ctrlKey || e.altKey) return;
        if (isLoginGateVisible()) return;
        if (isEditableElement(document.activeElement)) return;

        const otherOpenDialog = document.querySelector(`dialog[open]:not(#${DIALOG_ID})`);
        if (otherOpenDialog) return;

        e.preventDefault();
        const helpDialog = document.getElementById(DIALOG_ID);
        if (helpDialog?.open) {
            helpDialog.close('shortcut');
        } else {
            openHelpGuideDrawer();
        }
    });
}

if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', initHelpGuide, { once: true });
    } else {
        initHelpGuide();
    }
}

export default { initHelpGuide, openHelpGuideDrawer };
