/**
 * ProjectBrain v3.1.0 — Unified Workspace Copilot (`pm_copilot.js`)
 *
 * Mounted in `#copilotTab` (`/app/copilot`).
 * Combines:
 * - Top Unified Context & Quick Search Strip (AI status pill, Document Scope pill,
 *   Unified Docs + Source Code/Symbol Search with inline version picker & Pinning)
 * - Tab 1: Hỏi đáp & Phân tích (Tài liệu + Source) -> `POST /pm/search` + M8 Feedback Widget
 * - Tab 2: Tạo Tài liệu PM / BA -> `POST /pm/generate-doc` (+ Save to Document Hub + M8 Feedback)
 * - Tab 3: Tạo Testcase cho QC -> `POST /qa/generate-testcases`, UAT Cycle push, `.xlsx` export,
 *   Markdown/Gherkin copy, and M8 Feedback Widget.
 *
 * Strict XSS safety: every dynamic value is escaped via `PBWorkbench.escapeHTML`,
 * and Markdown is rendered via `PBWorkbench.renderSafeMarkdown`. Zero raw `<pre>` JSON dumps.
 */

import { PBWorkbench } from './workbench_bridge.js';

const esc = (val) => PBWorkbench.escapeHTML(val);
const PCOP_STYLE_ID = 'pmCopilotUxStyles';

function getCopilotLocale() {
    const i18nLoc = (typeof window !== 'undefined' && window.PB_I18N && typeof window.PB_I18N.getLocale === 'function')
        ? window.PB_I18N.getLocale()
        : '';
    const stored = (typeof localStorage !== 'undefined') ? localStorage.getItem('pb_locale') : '';
    const raw = i18nLoc || stored || 'vi';
    return String(raw || 'vi').toLowerCase().startsWith('en') ? 'en' : 'vi';
}

function isAdminAccount() {
    if (typeof PBWorkbench.getAccount !== 'function') return false;
    const acct = PBWorkbench.getAccount();
    if (!acct) return false;
    const role = String(acct.role || '').trim().toLowerCase();
    if (role === 'admin') return true;
    const active = String(acct.active_persona || '').trim().toLowerCase();
    return active === 'admin';
}

function renderAiSettingsLinkHtml() {
    if (!isAdminAccount()) return '';
    return `
        <a href="/app/admin/gateway" class="btn btn-secondary btn-sm" data-route="/app/admin/gateway" data-route-link title="AI Gateway &amp; Local LLM (quản trị)">
            <i class="fa-solid fa-server" aria-hidden="true"></i> AI Gateway
        </a>
    `;
}

const PCOP_LABELS = {
    tabQa: { vi: 'Hỏi đáp Tri thức', en: 'Knowledge Q&A' },
    tabDoc: { vi: 'Tạo Tài liệu', en: 'Create Document' },
    tabQc: { vi: 'Tạo Test Case', en: 'Create Test Case' },
    qaPlaceholder: { vi: 'Đặt câu hỏi về tài liệu, kiến trúc hoặc nghiệp vụ của dự án...', en: 'Ask a question about project documents, architecture, or business logic...' },
    send: { vi: 'Gửi câu hỏi', en: 'Send Question' },
    clearConversation: { vi: 'Xóa hội thoại', en: 'Clear Conversation' },
    starterAria: { vi: 'Gợi ý câu hỏi bắt đầu', en: 'Starter question suggestions' },
    starterArch: { vi: 'Tổng quan kiến trúc dự án này', en: 'Overview of this project architecture' },
    starterModules: { vi: 'Các module chính và luồng xử lý cốt lõi', en: 'Main modules and core processing flows' },
    starterNewbie: { vi: 'Tài liệu hướng dẫn cho thành viên mới', en: 'Getting-started docs for new team members' },
    verifiedHeading: { vi: 'Nguồn dẫn chứng đã xác thực', en: 'Verified Citations' },
    verifiedPill: { vi: 'Đã xác minh nguồn', en: 'Verified Sources' },
    uploadedBy: { vi: 'Người tải lên', en: 'Uploaded by' },
    uploadedAt: { vi: 'Thời gian', en: 'Time' },
    approvedBy: { vi: 'Người duyệt', en: 'Approved by' },
    version: { vi: 'Phiên bản', en: 'Version' },
    viewLive: { vi: 'Xem trực tiếp', en: 'View Live Preview' },
    compareChanges: { vi: 'So sánh', en: 'Compare' },
    download: { vi: 'Tải về', en: 'Download' },
    downloadLockedTooltip: { vi: 'Vai trò của bạn không có quyền tải tài liệu này xuống. Bạn chỉ có thể xem trực tiếp.', en: 'Your role is not permitted to download this document. You can only view it live.' },
    downloadLockedPill: { vi: 'Chỉ xem · Không có quyền tải về', en: 'View only · Download locked by role' },
    viewLiveTooltip: { vi: 'Xem trước tài liệu ngay trên trang', en: 'Preview this document inline' },
    compareTooltip: { vi: 'Mở so sánh thay đổi giữa các phiên bản tài liệu', en: 'Open version change comparison' },
    downloadTooltip: { vi: 'Tải xuống bản tài liệu đã xác minh', en: 'Download verified document' },
    citedSections: { vi: 'Phần trích dẫn', en: 'Cited sections' },
    previewTitle: { vi: 'Xem trước tài liệu', en: 'Document Preview' },
    openInHub: { vi: 'Mở trong Document Hub', en: 'Open in Document Hub' },
    close: { vi: 'Đóng', en: 'Close' },
    closeAria: { vi: 'Đóng cửa sổ xem trước', en: 'Close preview modal' },
    previewLoading: { vi: 'Đang tải nội dung tài liệu...', en: 'Loading document content...' },
    previewEmpty: { vi: 'Tài liệu chưa có nội dung hiển thị.', en: 'This document has no content to preview.' },
    previewNoUrl: { vi: 'Không có đường dẫn nội dung tài liệu để xem trước.', en: 'No document content URL available for preview.' },
    chatPlaceholderTitle: { vi: 'Câu hỏi hoặc yêu cầu phân tích (nhấn Ctrl + Enter để gửi)', en: 'Ask a question or request analysis (press Ctrl + Enter to send)' },
    threadHeading: { vi: 'Cuộc hội thoại', en: 'Conversation' },
    threadTurnCount: { vi: '{count} lượt', en: '{count} turns' },
    newConversation: { vi: 'Hội thoại mới', en: 'New Conversation' },
    finalizeToLearning: { vi: 'Chốt & Đưa vào Bộ học AI', en: 'Finalize & Save to Learning Hub' },
    editAnswer: { vi: 'Chỉnh sửa', en: 'Edit' },
    saveEdit: { vi: 'Lưu chỉnh sửa', en: 'Save Edit' },
    cancel: { vi: 'Hủy', en: 'Cancel' },
    editedBadge: { vi: 'Đã chỉnh sửa', en: 'Edited' },
    editSavedToast: { vi: 'Đã lưu chỉnh sửa — các lượt hỏi tiếp theo sẽ dùng nội dung này.', en: 'Edit saved — follow-up turns will use this answer.' },
    editEmptyWarn: { vi: 'Nội dung chỉnh sửa không được để trống.', en: 'Edited answer cannot be empty.' },
    appliedRulesBadge: { vi: 'Đã áp dụng {count} tri thức đã học', en: 'Applied {count} learned rule(s)' },
    rewriteWithAi: { vi: 'Viết lại với AI', en: 'Rewrite with AI' },
    rewritePlaceholder: { vi: 'Nhập yêu cầu viết lại hoặc bổ sung cho AI...', en: 'Enter rewrite or refinement instructions for AI...' },
    rewriteSubmit: { vi: 'Tạo bản mới', en: 'Generate New Version' },
    rewriteGenerating: { vi: 'Đang viết lại...', en: 'Rewriting...' },
    rewriteEmptyWarn: { vi: 'Vui lòng nhập yêu cầu viết lại cho AI.', en: 'Please enter a rewrite instruction for AI.' },
    rewriteDoneToast: { vi: 'Đã tạo phiên bản #{ver} của câu trả lời.', en: 'Generated version #{ver} of the answer.' },
    rewriteChipConcise: { vi: 'Ngắn gọn hơn', en: 'More concise' },
    rewriteChipDetailed: { vi: 'Chi tiết hơn kèm ví dụ', en: 'More detailed with examples' },
    rewriteChipPmBa: { vi: 'Theo góc nhìn PM/BA', en: 'From a PM/BA perspective' },
    saveToLearning: { vi: 'Đưa vào Bộ học AI', en: 'Save to Learning Hub' },
    savedToLearning: { vi: 'Đã đưa vào Bộ học AI', en: 'Saved to Learning Hub' },
    viewInLearningHub: { vi: 'Xem tại Bộ học AI', en: 'View in Learning Hub' },
    learningDialogTitle: { vi: 'Đưa tri thức vào Bộ học AI', en: 'Save Knowledge to AI Learning Hub' },
    learningQueryLabel: { vi: 'Câu hỏi / Chủ đề gốc', en: 'Original Question / Topic' },
    learningAnswerLabel: { vi: 'Kết quả cuối cùng đã chốt (Markdown)', en: 'Final Approved Answer (Markdown)' },
    learningTypeLabel: { vi: 'Loại tri thức', en: 'Knowledge Type' },
    learningRationaleLabel: { vi: 'Ghi chú bối cảnh', en: 'Context Note' },
    learningRationaleDefault: { vi: 'Tổng hợp từ cuộc hội thoại Copilot ({count} lượt)', en: 'Synthesized from Copilot conversation ({count} turns)' },
    learningSubmitBtn: { vi: 'Xác nhận đưa vào Bộ học AI', en: 'Confirm Save to Learning Hub' },
    learningSavingBtn: { vi: 'Đang lưu...', en: 'Saving...' },
    learningSavedToast: { vi: 'Đã đưa tri thức vào Bộ học AI chờ duyệt ({id}).', en: 'Saved to AI Learning Hub for review ({id}).' },
    learningEmptyWarn: { vi: 'Nội dung kết quả cuối cùng không được để trống.', en: 'Final approved answer cannot be empty.' },
    learningCloseAria: { vi: 'Đóng hộp thoại lưu tri thức', en: 'Close save to learning dialog' },
    copyMarkdown: { vi: 'Sao chép Markdown', en: 'Copy Markdown' },
    copySuccess: { vi: 'Đã sao chép câu trả lời Markdown.', en: 'Copied Markdown answer.' },
    copyFail: { vi: 'Sao chép thất bại: Clipboard không khả dụng', en: 'Copy failed: Clipboard unavailable' },
    youLabel: { vi: 'Bạn', en: 'You' },
    assistantLabel: { vi: 'Trợ lý Copilot', en: 'Copilot Assistant' },
    prevVersionAria: { vi: 'Phiên bản trước', en: 'Previous version' },
    nextVersionAria: { vi: 'Phiên bản sau', en: 'Next version' },
    waitingAi: { vi: '_Đang chờ phản hồi từ mô hình AI..._', en: '_Waiting for AI response..._' },
    emptyAnswer: { vi: '_Không có nội dung trả lời._', en: '_No answer content._' },
    stopGenerating: { vi: 'Dừng tạo', en: 'Stop' },
    streamingStatus: { vi: 'Đang hiển thị dần...', en: 'Streaming...' },
    includeSourceLabel: { vi: 'Kèm mã nguồn dự án', en: 'Include project source code' },
    codeDepthLabel: { vi: 'Độ sâu mã nguồn', en: 'Code depth' },
    codeDepthCompact: { vi: 'Gọn (12)', en: 'Compact (12)' },
    codeDepthBalanced: { vi: 'Cân bằng (24)', en: 'Balanced (24)' },
    codeDepthDeep: { vi: 'Chuyên sâu (40)', en: 'Deep (40)' },
    codeRepoFilterAria: { vi: 'Lọc biểu tượng mã nguồn theo kho mã nguồn', en: 'Filter code symbols by repository' },
    codeRepoAll: { vi: 'Tất cả', en: 'All' },
    codeShowAllBtn: { vi: 'Xem tất cả {count} biểu tượng mã nguồn', en: 'Show all {count} code symbols' },
    codeCollapseBtn: { vi: 'Thu gọn ({limit})', en: 'Collapse ({limit})' },
    codeEmptyRepo: { vi: 'Không có biểu tượng nào trong kho mã nguồn này.', en: 'No symbols found in this repository.' },
    codeEmptyAll: { vi: 'Không có symbol source code nào được tham chiếu.', en: 'No source code symbols referenced.' },
    useWsLabel: { vi: 'Chỉ dùng phạm vi tài liệu đang bật', en: 'Use active document scope only' },
    streamLabel: { vi: 'Hiện câu trả lời dần', en: 'Stream answer progressively' },
    sendingLabel: { vi: 'Đang trả lời...', en: 'Responding...' },
    analyzingLabel: { vi: 'Đang phân tích...', en: 'Analyzing...' },
    stoppedToast: { vi: 'Đã dừng tạo phản hồi.', en: 'Response generation stopped.' },
    fbType_domain_rule: { vi: 'Quy tắc nghiệp vụ (domain_rule)', en: 'Domain rule (domain_rule)' },
    fbType_wrong_fact: { vi: 'Sai sự thật / Logic sai (wrong_fact)', en: 'Wrong fact / logic (wrong_fact)' },
    fbType_outdated_doc: { vi: 'Tài liệu đã lỗi thời (outdated_doc)', en: 'Outdated document (outdated_doc)' },
    fbType_missing_context: { vi: 'Thiếu ngữ cảnh nghiệp vụ (missing_context)', en: 'Missing context (missing_context)' },
    fbType_hallucination: { vi: 'AI suy diễn / bịa đặt (hallucination)', en: 'Hallucination (hallucination)' },
    fbType_tone_format: { vi: 'Định dạng / Văn phong (tone_format)', en: 'Tone / format (tone_format)' },
    fbType_stakeholder_decision: { vi: 'Quyết định của Stakeholder (stakeholder_decision)', en: 'Stakeholder decision (stakeholder_decision)' },
    evidencePaneTitle: { vi: 'Tài liệu & Dẫn chứng', en: 'Sources & Evidence' },
    docEvidencePaneTitle: { vi: 'Tài liệu & Nguồn tham chiếu', en: 'Sources & References' },
    evidenceTabAll: { vi: 'Tất cả', en: 'All' },
    evidenceTabDocs: { vi: 'Tài liệu', en: 'Docs' },
    evidenceTabCode: { vi: 'Mã nguồn', en: 'Code' },
    evidenceCollapse: { vi: 'Thu gọn dẫn chứng', en: 'Hide evidence' },
    evidenceExpand: { vi: 'Xem dẫn chứng', en: 'Show evidence' },
    evidenceEmptyTitle: { vi: 'Chưa có dẫn chứng nào', en: 'No evidence yet' },
    evidenceEmptyHint: { vi: 'Đặt câu hỏi ở khung hội thoại bên phải — tài liệu xác thực và biểu tượng mã nguồn sẽ hiển thị song song tại đây để bạn đối chiếu mà không ngắt mạch chat.', en: 'Ask a question in the chat pane on the right — verified documents and source code symbols will appear here side by side without interrupting your conversation.' },
    evidenceTurnLabel: { vi: 'Lượt #{n}', en: 'Turn #{n}' },
    evidencePillDocs: { vi: '{n} tài liệu', en: '{n} docs' },
    evidencePillCode: { vi: '{n} mã nguồn', en: '{n} symbols' },
    evidencePillInspect: { vi: 'Xem dẫn chứng', en: 'Inspect sources' },
    evidenceViewing: { vi: 'Đang xem bên trái', en: 'Shown on left' },
    evidenceLoading: { vi: 'Đang đối chiếu tài liệu & mã nguồn...', en: 'Gathering supporting docs & code symbols...' },
    evidenceNoTurnCites: { vi: 'Lượt trả lời này chưa có tài liệu hay biểu tượng mã nguồn nào được tham chiếu.', en: 'No verified documents or code symbols were referenced for this turn.' },
    evidenceFilterNoDocs: { vi: 'Không có tài liệu nào trong lượt này.', en: 'No documents cited in this turn.' },
    evidenceFilterNoCode: { vi: 'Không có biểu tượng mã nguồn nào trong lượt này.', en: 'No source code symbols cited in this turn.' },
    evidencePinnedHint: { vi: 'Đang ghim {n} tài liệu ưu tiên', en: '{n} pinned document(s) ready' },
    evidenceWorkingSetHint: { vi: 'Phạm vi đang lọc: {n} tài liệu', en: 'Active scope: {n} document(s)' },
    evidenceTurnSelectAria: { vi: 'Chọn lượt trả lời để xem dẫn chứng', en: 'Select answer turn to inspect evidence' },
    evidenceTabsAria: { vi: 'Lọc loại dẫn chứng', en: 'Filter evidence type' },
    evidenceShowAllBtn: { vi: 'Xem tất cả', en: 'Show all' },
    retrievalToggle: { vi: 'Truy xuất', en: 'Retrieval' },
    retrievalTitle: { vi: 'Cài đặt truy xuất ngữ cảnh', en: 'Retrieval & Context Settings' },
    retrievalPresetStd: { vi: 'Chuẩn (20)', en: 'Standard (20)' },
    retrievalPresetLarge: { vi: 'Dự án lớn (80)', en: 'Large (80)' },
    retrievalPresetDeep: { vi: 'Chuyên sâu (200)', en: 'Deep (200)' },
    retrievalLimitLabel: { vi: 'Số nguồn tham chiếu (limit)', en: 'Source limit' },
    retrievalMinScoreLabel: { vi: 'Ngưỡng điểm tối thiểu', en: 'Min score threshold' },
    retrievalAuto: { vi: 'Tự động', en: 'Auto' },
    retrievalBudgetLabel: { vi: 'Ngân sách ngữ cảnh', en: 'Context budget' },
    retrievalChunksPerDocLabel: { vi: 'Tối đa đoạn / tài liệu', en: 'Max chunks / doc' },
    retrievalReset: { vi: 'Mặc định', en: 'Reset' },
    retrievalDone: { vi: 'Xong', en: 'Done' },
    retrievalCloseAria: { vi: 'Đóng cài đặt truy xuất', en: 'Close retrieval settings' }
};

const RETRIEVAL_STORAGE_KEY = 'pb_copilot_retrieval_v1';
const RETRIEVAL_BUDGET_OPTIONS = [12000, 24000, 48000, 64000, 96000];
const RETRIEVAL_CHUNKS_OPTIONS = [0, 2, 3, 5, 8];
const RETRIEVAL_DEFAULTS = {
    limit: 20,
    minScore: 0.20,
    maxContextTokens: 24000,
    maxChunksPerDoc: 0
};

function clampRetrievalSettings(raw) {
    const src = (raw && typeof raw === 'object') ? raw : {};
    const parsedLimit = Math.round(Number(src.limit));
    const limit = Number.isFinite(parsedLimit)
        ? Math.max(5, Math.min(300, parsedLimit))
        : RETRIEVAL_DEFAULTS.limit;
    const parsedMinScore = Number(src.minScore);
    const minScore = Number.isFinite(parsedMinScore)
        ? Math.max(0, Math.min(0.80, Math.round(parsedMinScore * 20) / 20))
        : RETRIEVAL_DEFAULTS.minScore;
    const parsedBudget = Number(src.maxContextTokens);
    const maxContextTokens = RETRIEVAL_BUDGET_OPTIONS.includes(parsedBudget)
        ? parsedBudget
        : RETRIEVAL_DEFAULTS.maxContextTokens;
    const parsedChunks = Number(src.maxChunksPerDoc);
    const maxChunksPerDoc = RETRIEVAL_CHUNKS_OPTIONS.includes(parsedChunks)
        ? parsedChunks
        : RETRIEVAL_DEFAULTS.maxChunksPerDoc;
    return { limit, minScore, maxContextTokens, maxChunksPerDoc };
}

function loadRetrievalSettings() {
    try {
        if (typeof localStorage === 'undefined') return { ...RETRIEVAL_DEFAULTS };
        const raw = localStorage.getItem(RETRIEVAL_STORAGE_KEY);
        if (!raw) return { ...RETRIEVAL_DEFAULTS };
        return clampRetrievalSettings(JSON.parse(raw));
    } catch (_) {
        return { ...RETRIEVAL_DEFAULTS };
    }
}

function saveRetrievalSettings(qaState = state.qa) {
    try {
        if (typeof localStorage === 'undefined' || !qaState) return;
        const clean = clampRetrievalSettings({
            limit: qaState.limit,
            minScore: qaState.minScore,
            maxContextTokens: qaState.maxContextTokens,
            maxChunksPerDoc: qaState.maxChunksPerDoc
        });
        localStorage.setItem(RETRIEVAL_STORAGE_KEY, JSON.stringify(clean));
    } catch (_) {
        // Ignore storage quota errors
    }
}

function formatTokenShort(tokens) {
    const num = Number(tokens);
    if (!Number.isFinite(num) || num <= 0) return '0';
    if (num >= 1000) {
        const k = num / 1000;
        return `${Number.isInteger(k) || k >= 10 ? Math.round(k) : k.toFixed(1)}k`;
    }
    return String(Math.round(num));
}

function formatRetrievalSummary(qaState = state.qa) {
    const cfg = clampRetrievalSettings(qaState);
    const scoreTxt = cfg.minScore > 0 ? `≥${cfg.minScore.toFixed(2)}` : trCop('retrievalAuto');
    return `Top ${cfg.limit} · ${scoreTxt} · ${formatTokenShort(cfg.maxContextTokens)} tok`;
}

function formatRetrievalMetaBadge(meta) {
    if (!meta || typeof meta !== 'object') return '';
    const parts = [];
    const matchedDocsCount = Array.isArray(meta.matched_docs) ? meta.matched_docs.length : meta.matched_docs;
    const rawSourceCount = meta.packed_memories ?? matchedDocsCount ?? meta.packed_docs ?? meta.source_count;
    const sourceCount = Number(rawSourceCount);
    if (Number.isFinite(sourceCount) && sourceCount > 0) {
        parts.push(`${sourceCount} ${getCopilotLocale() === 'vi' ? 'nguồn' : 'src'}`);
    }
    const estTokens = Number(meta.estimated_context_tokens ?? meta.context_tokens);
    const budgetTokens = Number(meta.budget_tokens ?? meta.max_context_tokens);
    if (Number.isFinite(estTokens) && estTokens > 0) {
        const budgetPart = Number.isFinite(budgetTokens) && budgetTokens > 0
            ? `/${formatTokenShort(budgetTokens)}`
            : '';
        parts.push(`~${formatTokenShort(estTokens)}${budgetPart} tok`);
    }
    return parts.join(' · ');
}

const VALID_LEARNING_FEEDBACK_TYPES = [
    'domain_rule',
    'wrong_fact',
    'outdated_doc',
    'missing_context',
    'hallucination',
    'tone_format',
    'stakeholder_decision'
];

const REWRITE_QUICK_CHIPS = [
    { labelKey: 'rewriteChipConcise' },
    { labelKey: 'rewriteChipDetailed' },
    { labelKey: 'rewriteChipPmBa' }
];

const CLIENT_MAX_LEARNING_CHARS = 4000;
const INTERNAL_MAX_LEARNING_CHARS = 16000;
const MAX_PERSISTED_TURNS = 40;
const CODE_SYMBOLS_PREVIEW_LIMIT = 12;
const LEARNING_DIALOG_ID = 'gesCopilotLearningDialog';

function trCop(key, vars = null) {
    const entry = PCOP_LABELS[key];
    if (!entry) return key;
    const locale = getCopilotLocale();
    let text = locale === 'vi' ? entry.vi : entry.en;
    if (vars && typeof vars === 'object') {
        text = text.replace(/\{([a-zA-Z0-9_]+)\}/g, (match, token) => {
            return Object.prototype.hasOwnProperty.call(vars, token) ? String(vars[token]) : match;
        });
    }
    return text;
}

function injectCopilotStyles() {
    if (typeof document === 'undefined' || document.getElementById(PCOP_STYLE_ID)) return;
    const style = document.createElement('style');
    style.id = PCOP_STYLE_ID;
    style.textContent = `
        .pcop-header-card {
            display: flex;
            flex-direction: column;
            align-items: stretch;
            gap: 0.55rem;
            padding: 0.72rem 0.95rem;
        }
        .pcop-header-top {
            display: flex;
            align-items: center;
            justify-content: space-between;
            flex-wrap: wrap;
            gap: 0.5rem 0.75rem;
        }
        .pcop-title {
            font-size: 1.02rem;
            gap: 0.42rem;
        }
        .pcop-header-subtitle {
            margin: 0.1rem 0 0;
            font-size: 0.76rem;
            color: var(--ges-muted, var(--text-muted));
        }
        .pcop-search-bar {
            display: flex;
            flex-wrap: wrap;
            gap: 0.45rem;
            align-items: center;
            width: 100%;
        }
        .pcop-search-input-main {
            flex: 1 1 260px;
            min-width: 0;
        }
        .pcop-search-filters-row {
            display: flex;
            flex-wrap: wrap;
            gap: 0.45rem;
            align-items: center;
            width: 100%;
            padding-top: 0.25rem;
        }
        .pcop-search-filters-row select {
            flex: 1 1 180px;
            max-width: 280px;
        }
        .pcop-filter-toggle-btn.has-active-filter {
            border-color: var(--ges-accent, var(--brand));
            color: var(--ges-accent, var(--brand));
            background: var(--ges-accent-soft, var(--brand-tint));
        }
        .pcop-pinned-bar.is-empty {
            padding: 0.28rem 0.62rem;
            font-size: 0.75rem;
        }
        .pcop-silent-rag-pill {
            display: inline-flex;
            align-items: center;
            gap: 0.35rem;
            font-weight: 600;
        }
        .ges-starter-chips {
            display: flex;
            flex-wrap: wrap;
            gap: 0.45rem;
            margin-top: 0.55rem;
        }
        .ges-starter-chip {
            cursor: pointer;
        }
        .pcop-shell {
            gap: 0.6rem;
        }
        .pcop-search-bar input,
        .pcop-search-bar select {
            min-height: 34px;
            font-size: 0.83rem;
        }
        .pcop-subnav {
            gap: 0.28rem;
            padding-bottom: 0.32rem;
        }
        .pcop-subnav-btn {
            padding: 0.36rem 0.76rem;
            font-size: 0.81rem;
        }
        .pcop-tab-body {
            gap: 0.65rem;
        }
        .pcop-panel-card {
            padding: 0.85rem 0.95rem;
        }
        .pcop-ask-card {
            display: flex;
            flex-direction: column;
            gap: 0.6rem;
        }
        .pcop-ask-card .pcop-ask-field {
            margin: 0;
        }
        .pcop-ask-card textarea {
            min-height: 78px;
            resize: vertical;
        }
        .pcop-starter-chips {
            margin-top: 0;
            gap: 0.4rem;
        }
        .pcop-starter-chips .ges-starter-chip {
            padding: 0.38rem 0.68rem;
            font-size: 0.78rem;
            border-radius: 8px;
            border: 1px solid var(--ges-border, var(--border-subtle));
            background: var(--ges-subtle, var(--bg-elevated));
        }
        .pcop-controls-row {
            margin-top: 0;
            align-items: center;
        }
        .pcop-answer-card {
            padding: 0.85rem 0.95rem;
        }
        .pcop-tab-body .pb-citations-panel {
            padding: 0.65rem 0.75rem;
            gap: 0.5rem;
        }
        .pcop-tab-body .pb-citation-actions .btn {
            min-height: 28px;
            padding: 0.24rem 0.58rem;
            font-size: 0.75rem;
        }
        .pcop-qc-stream-preview {
            display: flex;
            flex-direction: column;
            gap: 0.55rem;
            padding: 0.85rem 0.95rem;
            border-left: 3px solid var(--brand);
        }
        .pcop-qc-stream-preview.is-stopped {
            border-left-color: var(--amber);
        }
        .pcop-qc-stream-head {
            display: flex;
            align-items: center;
            justify-content: space-between;
            gap: 0.5rem;
            flex-wrap: wrap;
        }
        .pcop-qc-stream-badges {
            display: flex;
            align-items: center;
            gap: 0.4rem;
            flex-wrap: wrap;
        }
        .pcop-qc-progress-track {
            width: 100%;
            height: 8px;
            background: var(--bg-elevated);
            border: 1px solid var(--border-subtle);
            border-radius: 999px;
            overflow: hidden;
        }
        .pcop-qc-progress-fill {
            height: 100%;
            background: var(--brand);
            border-radius: 999px;
        }
        .pcop-qc-progress-fill.is-stopped {
            background: var(--amber);
        }
        .pcop-qc-stream-output {
            margin: 0;
            padding: 0.65rem 0.75rem;
            max-height: 220px;
            overflow: auto;
            border: 1px solid var(--border-subtle);
            border-radius: var(--radius-sm);
            background: var(--bg-canvas);
            color: var(--text-primary);
            font-size: 0.78rem;
            line-height: 1.45;
            white-space: pre-wrap;
            word-break: break-word;
        }
    `;
    document.head.appendChild(style);
}

const QUICK_PROMPTS = [
    'Phân tích độ lệch (gap) giữa tài liệu và source hiện tại',
    'Tóm tắt rủi ro release và các điểm cần lưu ý',
    'Giải thích luồng nghiệp vụ và API liên quan',
    'So sánh thay đổi quan trọng ở phiên bản tài liệu mới nhất'
];

const STARTER_PROMPTS = [
    { labelKey: 'starterArch' },
    { labelKey: 'starterModules' },
    { labelKey: 'starterNewbie' }
];

const PM_DOC_TEMPLATES = [
    { value: 'status_report', label: 'Báo cáo tiến độ (Status Report)' },
    { value: 'prd', label: 'Product Requirement Document (PRD)' },
    { value: 'srs', label: 'Software Requirements Specification (SRS)' },
    { value: 'brd', label: 'Business Requirements Document (BRD)' },
    { value: 'user_story', label: 'User Stories & Acceptance Criteria' },
    { value: 'gherkin_ac', label: 'Gherkin Acceptance Criteria (BDD)' },
    { value: 'gap_analysis', label: 'Phân tích độ lệch (Gap Analysis)' },
    { value: 'api_contract', label: 'Đặc tả API & Event Contract' },
    { value: 'change_request', label: 'Yêu cầu thay đổi (Change Request / CR)' },
    { value: 'adr', label: 'Architecture Decision Record (ADR)' },
    { value: 'release_notes', label: 'Ghi chú phát hành (Release Notes)' },
    { value: 'roadmap', label: 'Lộ trình sản phẩm (Roadmap)' }
];

let hostTabEl = null;
let rootEl = null;
let mounted = false;
let subscribersBound = false;
let lazyFeedbackPromise = null;
const citationDelegatedRoots = new WeakSet();
const chatDelegatedRoots = new WeakSet();
let learningDialogEl = null;
let learningDialogTargetTurnId = null;
let turnIdSeq = 0;

const state = {
    projectId: 'default',
    sourceId: '',
    branch: 'main',
    activeTab: 'qa', // 'qa' | 'doc' | 'qc'

    // Top bar metadata
    aiSettings: null,
    aiSettingsLoading: false,
    sourcesList: [],
    branchOptions: ['main'],

    // Unified quick search & pinning
    search: {
        sourceFilter: '',
        branchFilter: 'main',
        filtersOpen: false,
        query: '',
        loading: false,
        error: '',
        hasSearched: false,
        trayOpen: false,
        sourceDocs: [], // Verified source_documents returned alongside search payloads
        docs: [], // [{ doc_key, title, folder_path, doc_role, available_versions, selected_version, snippet }]
        symbols: [] // [{ name, kind, file_path, source_id, branch, signature }]
    },
    pinnedDocs: [], // [{ docKey, version, title, folderPath }]

    // Project docs cache (for QC dropdowns & version lookups)
    projectDocs: [],
    docVersionsCache: new Map(), // docKey -> string[]
    projectTemplates: [], // Dynamic templates loaded from GET /templates
    templatesCache: new Map(), // projectId -> template[]
    templatesLoading: false,

    // Tab 1: Hỏi đáp & Phân tích (ChatGPT-Style Multi-Turn Thread)
    qa: {
        prompt: '',
        includeSourceCode: true,
        graphLimit: 24,
        ...loadRetrievalSettings(),
        retrievalPopoverOpen: false,
        useWorkingSet: true,
        useStreaming: true,
        streamingOverridden: false,
        loading: false,
        streaming: false,
        abortController: null,
        error: '',
        result: null,
        lastQuery: '',
        thread: [],
        editingTurnId: null,
        editingDraft: '',
        rewritingTurnId: null,
        rewriteInput: '',
        rewriteBusyTurnId: null,
        rewriteError: {},
        activeStreamTurnId: null,
        selectedEvidenceTurnId: null,
        evidenceCollapsed: false,
        evidenceTab: 'all',
        expandedCodeTurns: {},
        codeRepoFilter: {}
    },

    // Tab 2: Tạo Tài liệu PM / BA
    doc: {
        templateKey: 'prd',
        templateId: '',
        prompt: '',
        includeSourceCode: true,
        useWorkingSet: true,
        useStreaming: true,
        streamingOverridden: false,
        saveAsDoc: false,
        docKey: '',
        title: '',
        folderPath: '/',
        changeSummary: '',
        loading: false,
        streaming: false,
        abortController: null,
        error: '',
        result: null,
        lastPrompt: '',
        exportingTemplate: false
    },

    // Tab 3: Tạo Testcase cho QC
    qc: {
        mode: 'doc_and_source', // 'doc_and_source' | 'doc_diff'
        docKey: '',
        docVersion: '',
        fromVersion: '',
        toVersion: '',
        templateId: '',
        prompt: '',
        includeSourceCode: true,
        useWorkingSet: true,
        useStreaming: true,
        streamingOverridden: false,
        streaming: false,
        abortController: null,
        streamText: '',
        streamPhase: '',
        streamProgress: 0,
        streamMeta: null,
        stoppedByUser: false,
        maxCases: 15,
        loading: false,
        error: '',
        result: null,
        testcases: [],
        selectedIndices: new Set(),
        uatCycles: [],
        selectedCycleId: '',
        quickCycleOpen: false,
        quickCycleName: '',
        quickCycleTag: '',
        quickCycleSaving: false,
        saveSetOpen: false,
        saveSetTitle: '',
        saveSetAuthor: '',
        savingMemberSet: false,
        lastSavedSetId: '',
        pushingUat: false,
        pushProgressText: '',
        exportingXlsx: false
    }
};

// =========================================================================
// Helper Utilities
// =========================================================================

function getSafeBranch(rawBranch) {
    const b = String(rawBranch || '').trim();
    if (!b || b === '%' || b === '*') return 'main';
    return b;
}

function extractProjectIdValue(value) {
    if (typeof value === 'string') return value.trim();
    if (value && typeof value === 'object') {
        const pid = value.projectId ?? value.project_id ?? value.baseProject ?? value.id ?? '';
        return typeof pid === 'string' ? pid.trim() : '';
    }
    return '';
}

function getActiveProjectIdForCopilot() {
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
    try {
        const wb = typeof window !== 'undefined' ? window.PBWorkbench : null;
        if (wb && typeof wb.getActiveProject === 'function') {
            const pid = extractProjectIdValue(wb.getActiveProject());
            if (pid) candidates.push(pid);
        }
    } catch (_) {
        // Ignore bridge errors.
    }
    try {
        if (PBWorkbench && typeof PBWorkbench.getActiveProject === 'function') {
            const pid = extractProjectIdValue(PBWorkbench.getActiveProject());
            if (pid) candidates.push(pid);
        }
    } catch (_) {
        // Ignore bridge errors.
    }
    if (state.projectId) candidates.push(String(state.projectId).trim());
    try {
        if (PBWorkbench && typeof PBWorkbench.getContext === 'function') {
            const pid = extractProjectIdValue(PBWorkbench.getContext() || {});
            if (pid) candidates.push(pid);
        }
    } catch (_) {
        // Ignore context errors.
    }
    const cleaned = candidates.filter((pid) => pid && pid !== '*');
    const nonDefault = cleaned.find((pid) => pid.toLowerCase() !== 'default');
    return nonDefault || cleaned[0] || '';
}

async function copyText(text, containerEl = null) {
    const str = String(text ?? '');
    try {
        if (typeof window !== 'undefined' && window.PBWorkbench && typeof window.PBWorkbench.copyText === 'function') {
            const ok = await window.PBWorkbench.copyText(str, containerEl);
            if (ok) return true;
        } else if (PBWorkbench && typeof PBWorkbench.copyText === 'function') {
            const ok = await PBWorkbench.copyText(str, containerEl);
            if (ok) return true;
        }
    } catch (_) {
        // Fall through to the local top-layer-safe copy fallback.
    }
    if (typeof document === 'undefined') return false;
    const host = (containerEl && containerEl.isConnected ? containerEl : null)
        || document.querySelector('dialog[open]')
        || document.body;
    if (!host) return false;
    const previousFocus = document.activeElement;
    const field = document.createElement('textarea');
    field.value = str;
    field.setAttribute('readonly', '');
    field.style.cssText = 'position:fixed;top:0;left:-9999px;opacity:0;';
    host.appendChild(field);
    let ok = false;
    try {
        field.focus({ preventScroll: true });
        field.select();
        field.setSelectionRange(0, str.length);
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

function getShortProviderLabel(provider) {
    const key = String(provider || '').toLowerCase();
    if (key === 'local_rag') return 'Local RAG';
    if (key === 'gemini') return 'Gemini';
    if (key === 'openai') return 'OpenAI';
    if (key === 'ollama') return 'Ollama';
    if (key === 'minimax') return 'MiniMax';
    if (key === 'local_ai') return 'Local AI';
    return provider ? String(provider) : 'Auto';
}

function normalizeVersionsList(rawVersions, fallbackVer = '') {
    const list = [];
    const seen = new Set();
    const pushVer = (v) => {
        if (v === null || v === undefined) return;
        const s = typeof v === 'object'
            ? String(v.version || v.version_label || v.label || v.tag || '').trim()
            : String(v).trim();
        if (s && !seen.has(s)) {
            seen.add(s);
            list.push(s);
        }
    };
    if (Array.isArray(rawVersions)) {
        rawVersions.forEach(pushVer);
    }
    if (fallbackVer) pushVer(fallbackVer);
    if (list.length === 0) list.push('latest');
    return list;
}

function normalizeDocItem(raw) {
    if (!raw || typeof raw !== 'object') return null;
    const docKey = String(raw.doc_key || raw.key || raw.id || '').trim();
    if (!docKey) return null;
    const latestVer = String(raw.latest_version || raw.current_version || raw.version || '').trim();
    const versions = normalizeVersionsList(
        raw.available_versions || raw.versions || raw.version_list,
        latestVer
    );
    return {
        doc_key: docKey,
        title: String(raw.title || raw.name || docKey),
        folder_path: String(raw.folder_path || raw.folder || '/'),
        doc_role: String(raw.doc_role || raw.role || ''),
        snippet: String(raw.matched_snippet || raw.snippet || raw.summary || ''),
        available_versions: versions,
        selected_version: latestVer && versions.includes(latestVer) ? latestVer : versions[0]
    };
}

function normalizeSymbolItem(raw) {
    if (!raw || typeof raw !== 'object') return null;
    const name = String(raw.name || raw.symbol || raw.label || raw.qualified_name || raw.id || '').trim();
    if (!name) return null;
    return {
        name,
        kind: String(raw.kind || raw.node_type || raw.type || 'symbol'),
        file_path: String(raw.file_path || raw.source_file || raw.path || ''),
        source_id: String(raw.source_id || raw.source || ''),
        branch: String(raw.branch || ''),
        signature: String(raw.signature || raw.snippet || raw.docstring || '')
    };
}

// =========================================================================
// Verified Source Documents (Citations), Provenance & Inline Preview Modal
// =========================================================================

let docPreviewModalEl = null;
let docPreviewRequestId = 0;

function normalizeCitationSections(raw) {
    if (Array.isArray(raw)) {
        return raw
            .map((item) => (typeof item === 'string' ? item : (item && typeof item === 'object' ? (item.heading || item.title || item.section || '') : String(item ?? ''))))
            .map((s) => String(s || '').trim())
            .filter(Boolean);
    }
    if (typeof raw === 'string' && raw.trim()) {
        try {
            const parsed = JSON.parse(raw);
            if (Array.isArray(parsed)) {
                return parsed.map((v) => String(v || '').trim()).filter(Boolean);
            }
        } catch (_) {
            // Plain section label string
        }
        return [raw.trim()];
    }
    return [];
}

function normalizeSourceDocument(raw, fallbackIndex = 0) {
    if (!raw || typeof raw !== 'object') return null;
    const docKey = String(raw.doc_key || raw.key || raw.id || '').trim();
    const title = String(raw.title || raw.name || raw.filename || docKey || `Document #${fallbackIndex + 1}`).trim();
    const filename = String(raw.filename || '').trim();
    if (!docKey && !title && !filename) return null;
    const versionCountRaw = Number(raw.version_count);
    const versionCount = Number.isFinite(versionCountRaw) && versionCountRaw >= 0 ? versionCountRaw : 0;
    const rawHasChanges = raw.has_changes;
    return {
        doc_key: docKey,
        title,
        filename,
        folder_path: String(raw.folder_path || raw.folder || '/').trim() || '/',
        source_id: String(raw.source_id || raw.source || '').trim(),
        scope: String(raw.scope || '').trim(),
        doc_role: String(raw.doc_role || raw.role || '').trim(),
        version: String(raw.version || raw.doc_version || raw.version_label || '').trim(),
        status: String(raw.status || '').trim(),
        uploaded_by: String(raw.uploaded_by || raw.created_by || raw.created_by_username || '').trim(),
        created_at: String(raw.created_at || '').trim(),
        approved_by: String(raw.approved_by || '').trim(),
        approved_at: String(raw.approved_at || '').trim(),
        version_count: versionCount,
        has_changes: rawHasChanges === true || ((rawHasChanges === undefined || rawHasChanges === null) && versionCount > 1),
        previous_version: String(raw.previous_version || '').trim(),
        change_summary: String(raw.change_summary || '').trim(),
        cited_sections: normalizeCitationSections(raw.cited_sections),
        can_view: raw.can_view === true,
        can_download: raw.can_download === true,
        can_diff: raw.can_diff === true,
        view_url: String(raw.view_url || '').trim(),
        content_api: String(raw.content_api || '').trim(),
        download_api: raw.download_api ? String(raw.download_api).trim() : '',
        diff_url: raw.diff_url ? String(raw.diff_url).trim() : ''
    };
}

function formatCitationTime(rawValue) {
    const raw = String(rawValue ?? '').trim();
    if (!raw) return '';
    let date;
    if (/^\d+(\.\d+)?$/.test(raw)) {
        const numeric = Number(raw);
        if (!Number.isFinite(numeric) || numeric <= 0) return '';
        date = new Date(numeric < 1e12 ? numeric * 1000 : numeric);
    } else {
        date = new Date(raw);
    }
    if (Number.isNaN(date.getTime())) return raw;
    try {
        return date.toLocaleString('vi-VN', {
            day: '2-digit',
            month: '2-digit',
            year: 'numeric',
            hour: '2-digit',
            minute: '2-digit'
        });
    } catch (_) {
        return raw;
    }
}

function getCitationStatusMeta(rawStatus) {
    const status = String(rawStatus || '').trim();
    const lower = status.toLowerCase();
    if (!status || lower === 'active') return { label: status ? 'Active' : 'Active', cls: 'success' };
    if (lower === 'approved' || lower === 'auto_approved') return { label: 'Approved', cls: 'success' };
    if (lower === 'draft' || lower === 'in_review' || lower === 'pending') return { label: lower === 'draft' ? 'Draft' : 'In Review', cls: 'warning' };
    if (lower === 'archived' || lower === 'deprecated') return { label: status, cls: 'muted' };
    return { label: status, cls: 'info' };
}

function sanitizeCitationFilename(rawName, fallback = 'document') {
    const cleaned = String(rawName || '')
        .replace(/[\\/]+/g, '_')
        .replace(/[^a-zA-Z0-9._-]+/g, '_')
        .replace(/^\.+/, '')
        .replace(/_+/g, '_')
        .slice(0, 160);
    return cleaned || fallback;
}

function sanitizeCitationUrl(rawUrl) {
    const value = String(rawUrl || '').trim();
    if (!value) return '';
    if (/[\u0000-\u001f\u007f]/.test(value)) return '';
    if (/^https?:\/\//i.test(value) || /^\/(?!\/)/.test(value) || /^#/.test(value)) {
        return value;
    }
    return '';
}

function getCitationAuthHeaders(extra = {}) {
    const base = (typeof PBWorkbench.getAuthHeaders === 'function')
        ? (PBWorkbench.getAuthHeaders() || {})
        : {};
    return { ...(base || {}), ...(extra || {}) };
}

function generateTurnId(prefix = 't') {
    turnIdSeq += 1;
    return `${prefix}_${Date.now().toString(36)}_${turnIdSeq.toString(36)}`;
}

function getThreadStorageKey(projectId = state.projectId) {
    const pid = String(projectId || 'default').trim() || 'default';
    return `pb_copilot_thread_${pid}`;
}

function canSubmitLearning() {
    if (typeof PBWorkbench.hasCapability !== 'function') return false;
    return Boolean(PBWorkbench.hasCapability('learning:submit_feedback'));
}

function normalizeThreadTurn(raw) {
    if (!raw || typeof raw !== 'object') return null;
    const role = raw.role === 'user' ? 'user' : (raw.role === 'assistant' ? 'assistant' : '');
    if (!role) return null;
    const id = String(raw.id || '').trim() || generateTurnId(role === 'user' ? 'u' : 'a');
    const ts = Number.isFinite(Number(raw.ts)) ? Number(raw.ts) : Date.now();
    const content = typeof raw.content === 'string' ? raw.content : String(raw.content ?? '');
    if (role === 'user') {
        return { id, role: 'user', content, ts };
    }
    const rawVersions = Array.isArray(raw.versions) && raw.versions.length > 0
        ? raw.versions.map((v) => String(v ?? ''))
        : [content];
    const clampedIdx = Math.max(0, Math.min(rawVersions.length - 1, Number.isInteger(Number(raw.activeVersionIdx)) ? Number(raw.activeVersionIdx) : rawVersions.length - 1));
    const activeContent = rawVersions[clampedIdx] !== undefined ? rawVersions[clampedIdx] : content;
    return {
        id,
        role: 'assistant',
        content: activeContent,
        originalContent: typeof raw.originalContent === 'string' ? raw.originalContent : (rawVersions[0] || activeContent),
        versions: rawVersions,
        activeVersionIdx: clampedIdx,
        edited: Boolean(raw.edited),
        citations: Array.isArray(raw.citations) ? raw.citations : [],
        refData: (raw.refData && typeof raw.refData === 'object') ? { ...raw.refData } : null,
        appliedRules: Array.isArray(raw.appliedRules) ? raw.appliedRules : [],
        providerUsed: String(raw.providerUsed || ''),
        modelUsed: String(raw.modelUsed || ''),
        streaming: false,
        savedToLearning: Boolean(raw.savedToLearning),
        learningFeedbackId: raw.learningFeedbackId ? String(raw.learningFeedbackId) : null,
        ts
    };
}

function syncLegacyQaResultFromThread() {
    const thread = Array.isArray(state.qa.thread) ? state.qa.thread : [];
    const lastAssistant = [...thread].reverse().find((t) => t && t.role === 'assistant');
    const lastUser = [...thread].reverse().find((t) => t && t.role === 'user');
    if (lastUser) {
        state.qa.lastQuery = lastUser.content || '';
    }
    if (lastAssistant) {
        state.qa.result = {
            ...(lastAssistant.refData || {}),
            results: lastAssistant.content || '',
            source_documents: Array.isArray(lastAssistant.citations) ? lastAssistant.citations : [],
            applied_learned_rules: Array.isArray(lastAssistant.appliedRules) ? lastAssistant.appliedRules : [],
            provider_used: lastAssistant.providerUsed || lastAssistant.refData?.provider_used || '',
            model_used: lastAssistant.modelUsed || lastAssistant.refData?.model_used || ''
        };
    } else if (thread.length === 0) {
        state.qa.result = null;
        state.qa.lastQuery = '';
    }
}

function saveQaThreadToStorage(projectId = state.projectId) {
    if (typeof sessionStorage === 'undefined') return;
    try {
        const key = getThreadStorageKey(projectId);
        const list = Array.isArray(state.qa.thread) ? state.qa.thread : [];
        if (list.length === 0) {
            sessionStorage.removeItem(key);
            return;
        }
        const trimmed = list.slice(-MAX_PERSISTED_TURNS).map((t) => {
            if (t.role === 'user') {
                return { id: t.id, role: 'user', content: t.content, ts: t.ts };
            }
            return {
                id: t.id,
                role: 'assistant',
                content: t.content,
                originalContent: t.originalContent,
                versions: t.versions,
                activeVersionIdx: t.activeVersionIdx,
                edited: Boolean(t.edited),
                citations: Array.isArray(t.citations) ? t.citations : [],
                refData: t.refData || null,
                appliedRules: Array.isArray(t.appliedRules) ? t.appliedRules : [],
                providerUsed: t.providerUsed || '',
                modelUsed: t.modelUsed || '',
                streaming: false,
                savedToLearning: Boolean(t.savedToLearning),
                learningFeedbackId: t.learningFeedbackId || null,
                ts: t.ts
            };
        });
        sessionStorage.setItem(key, JSON.stringify(trimmed));
    } catch (_) {
        // Ignore sessionStorage quota or privacy mode errors.
    }
}

function loadQaThreadFromStorage(projectId = state.projectId) {
    state.qa.editingTurnId = null;
    state.qa.editingDraft = '';
    state.qa.rewritingTurnId = null;
    state.qa.rewriteInput = '';
    state.qa.rewriteBusyTurnId = null;
    state.qa.rewriteError = {};
    state.qa.activeStreamTurnId = null;
    state.qa.selectedEvidenceTurnId = null;
    state.qa.expandedCodeTurns = {};
    state.qa.codeRepoFilter = {};
    if (typeof sessionStorage === 'undefined') {
        state.qa.thread = [];
        syncLegacyQaResultFromThread();
        return;
    }
    try {
        const raw = sessionStorage.getItem(getThreadStorageKey(projectId));
        if (!raw) {
            state.qa.thread = [];
            syncLegacyQaResultFromThread();
            return;
        }
        const parsed = JSON.parse(raw);
        state.qa.thread = Array.isArray(parsed)
            ? parsed.map(normalizeThreadTurn).filter(Boolean)
            : [];
    } catch (_) {
        state.qa.thread = [];
    }
    syncLegacyQaResultFromThread();
}

function findQaTurn(turnId) {
    if (!turnId || !Array.isArray(state.qa.thread)) return null;
    return state.qa.thread.find((t) => t && t.id === turnId) || null;
}

function getLatestAssistantTurn() {
    const thread = Array.isArray(state.qa.thread) ? state.qa.thread : [];
    for (let i = thread.length - 1; i >= 0; i -= 1) {
        if (thread[i] && thread[i].role === 'assistant') return thread[i];
    }
    return null;
}

function getLatestCompletedAssistantTurn() {
    const thread = Array.isArray(state.qa.thread) ? state.qa.thread : [];
    for (let i = thread.length - 1; i >= 0; i -= 1) {
        const t = thread[i];
        if (t && t.role === 'assistant' && !t.streaming && String(t.content || '').trim()) {
            return t;
        }
    }
    return null;
}

function getQaPairCount() {
    const thread = Array.isArray(state.qa.thread) ? state.qa.thread : [];
    return thread.filter((t) => t && t.role === 'user').length;
}

function getAssistantTurns() {
    const thread = Array.isArray(state.qa.thread) ? state.qa.thread : [];
    const list = [];
    let turnNumber = 0;
    for (const turn of thread) {
        if (turn && turn.role === 'assistant') {
            turnNumber += 1;
            list.push({ turn, turnNumber });
        }
    }
    return list;
}

function getSelectedEvidenceTurn() {
    const assistantTurns = getAssistantTurns();
    if (assistantTurns.length === 0) return null;
    const selectedId = state.qa.selectedEvidenceTurnId;
    if (selectedId) {
        const match = assistantTurns.find((entry) => entry.turn.id === selectedId);
        if (match) return match.turn;
    }
    return assistantTurns[assistantTurns.length - 1].turn;
}

function buildTurnRefPayload(turn) {
    if (!turn || typeof turn !== 'object') return {};
    return {
        ...(turn.refData || {}),
        results: String(turn.content ?? ''),
        source_documents: Array.isArray(turn.citations) ? turn.citations : [],
        applied_learned_rules: Array.isArray(turn.appliedRules) ? turn.appliedRules : []
    };
}

function getEvidenceCountsForPayload(sourceDocs, refPayload) {
    const verifiedCount = Array.isArray(sourceDocs)
        ? sourceDocs.filter((raw, idx) => Boolean(normalizeSourceDocument(raw, idx))).length
        : 0;
    const rawMems = Array.isArray(refPayload?.referenced_docs)
        ? refPayload.referenced_docs
        : (Array.isArray(refPayload?.source_memories) ? refPayload.source_memories : []);
    const silentRag = Boolean(state.aiSettings?.silent_rag || refPayload?.silent_rag);
    const refDocsCount = silentRag ? 0 : rawMems.length;
    const docCount = Math.max(verifiedCount, refDocsCount);
    const graphMatches = Array.isArray(refPayload?.graph_matches)
        ? refPayload.graph_matches
        : (Array.isArray(refPayload?.source_symbols) ? refPayload.source_symbols : []);
    const codeCount = graphMatches.length;
    const crossCount = Array.isArray(refPayload?.cross_source_relations) ? refPayload.cross_source_relations.length : 0;
    return {
        verifiedCount,
        refDocsCount,
        docCount,
        codeCount,
        crossCount,
        totalCount: docCount + codeCount
    };
}

function formatEvidencePillSummary(counts) {
    const parts = [];
    if (counts.docCount > 0) parts.push(trCop('evidencePillDocs', { n: counts.docCount }));
    if (counts.codeCount > 0) parts.push(trCop('evidencePillCode', { n: counts.codeCount }));
    if (parts.length > 0) return parts.join(' · ');
    if (counts.crossCount > 0) return `${counts.crossCount} cross-source`;
    return trCop('evidencePillInspect');
}

function scrollChatThreadToBottom(smooth = false) {
    if (!rootEl) return;
    const threadEl = rootEl.querySelector('#pcopChatThread');
    if (!threadEl) return;
    try {
        if (smooth && typeof threadEl.scrollTo === 'function') {
            threadEl.scrollTo({ top: threadEl.scrollHeight, behavior: 'smooth' });
        } else {
            threadEl.scrollTop = threadEl.scrollHeight;
        }
    } catch (_) {
        threadEl.scrollTop = threadEl.scrollHeight;
    }
}

function buildConversationHistoryBefore(endExclusiveIndex) {
    const thread = Array.isArray(state.qa.thread) ? state.qa.thread : [];
    return thread
        .slice(0, Math.max(0, endExclusiveIndex))
        .filter((t) => t && (t.role === 'user' || t.role === 'assistant') && String(t.content || '').trim())
        .map((t) => ({ role: t.role, content: String(t.content) }));
}

function resolveCitationRawDocs(scope, turnId = '') {
    if (scope === 'doc') {
        return Array.isArray(state.doc.result?.source_documents) ? state.doc.result.source_documents : [];
    }
    if (scope === 'search') {
        return Array.isArray(state.search.sourceDocs) ? state.search.sourceDocs : [];
    }
    if (turnId) {
        const turn = findQaTurn(turnId);
        if (turn && Array.isArray(turn.citations)) return turn.citations;
    }
    return Array.isArray(state.qa.result?.source_documents) ? state.qa.result.source_documents : [];
}

function renderCitationChangesHtml(doc, { alwaysShowSummary = false } = {}) {
    const versionLabel = doc.version || doc.previous_version || 'latest';
    if (doc.has_changes) {
        const prevLabel = doc.previous_version || 'phiên bản trước';
        const summaryHtml = doc.change_summary
            ? `<span class="pb-citation-change-summary">${esc(doc.change_summary)}</span>`
            : '';
        return `
            <span class="status-tag warning pb-citation-change-badge">
                <i class="fa-solid fa-code-compare" aria-hidden="true"></i>
                Đã cập nhật từ ${esc(prevLabel)} → ${esc(doc.version || versionLabel)}
            </span>
            ${summaryHtml}
        `;
    }
    const summaryHtml = (alwaysShowSummary && doc.change_summary)
        ? `<span class="pb-citation-change-summary">${esc(doc.change_summary)}</span>`
        : '';
    return `
        <span class="status-tag muted pb-citation-original-badge">
            <i class="fa-regular fa-file" aria-hidden="true"></i> Bản gốc ${esc(doc.version || '—')}
        </span>
        ${summaryHtml}
    `;
}

function renderCitationProvenanceHtml(doc, { includeApprovedAt = false } = {}) {
    const uploadedBy = doc.uploaded_by || '—';
    const createdAt = formatCitationTime(doc.created_at) || '—';
    const approvedByHtml = doc.approved_by
        ? `<span class="pb-citation-provenance-item"><i class="fa-solid fa-user-check" aria-hidden="true"></i> ${esc(trCop('approvedBy'))}: <strong>${esc(doc.approved_by)}</strong>${includeApprovedAt && doc.approved_at ? ` <span class="pb-citation-approved-at">(${esc(formatCitationTime(doc.approved_at))})</span>` : ''}</span>`
        : '';
    return `
        <span class="pb-citation-provenance-item"><i class="fa-solid fa-user-pen" aria-hidden="true"></i> ${esc(trCop('uploadedBy'))}: <strong>${esc(uploadedBy)}</strong></span>
        <span class="pb-citation-provenance-item"><i class="fa-regular fa-clock" aria-hidden="true"></i> ${esc(trCop('uploadedAt'))}: <strong>${esc(createdAt)}</strong></span>
        ${approvedByHtml}
    `;
}

function renderCitationSectionsHtml(doc) {
    if (!Array.isArray(doc.cited_sections) || doc.cited_sections.length === 0) return '';
    return `
        <div class="pb-citation-sections" aria-label="${esc(trCop('citedSections'))}">
            <span class="pb-citation-sections-label"><i class="fa-solid fa-quote-left" aria-hidden="true"></i> ${esc(trCop('citedSections'))}:</span>
            <div class="pb-citation-section-pills">
                ${doc.cited_sections.map((section) => `<span class="pb-citation-section-pill">${esc(section)}</span>`).join('')}
            </div>
        </div>
    `;
}

function renderSourceDocumentCardHtml(doc, originalIndex, scope, turnId = '') {
    const statusMeta = getCitationStatusMeta(doc.status);
    const titleText = doc.title || doc.filename || doc.doc_key || 'Tài liệu';
    const showFilename = Boolean(doc.filename && doc.filename !== titleText);
    const canView = doc.can_view === true;
    const canDiff = doc.can_diff === true && Boolean(doc.diff_url);
    const canDownload = doc.can_download === true && Boolean(doc.download_api);
    const viewOnly = !canDownload;
    const turnAttr = turnId ? ` data-citation-turn-id="${esc(turnId)}"` : '';

    const viewBtnHtml = canView
        ? `<button type="button" class="btn btn-secondary btn-sm" data-citation-action="view" data-citation-scope="${esc(scope)}"${turnAttr} data-citation-index="${originalIndex}" title="${esc(trCop('viewLiveTooltip'))}">
                <i class="fa-regular fa-eye" aria-hidden="true"></i> ${esc(trCop('viewLive'))}
            </button>`
        : '';
    const diffBtnHtml = canDiff
        ? `<button type="button" class="btn btn-secondary btn-sm" data-citation-action="diff" data-citation-scope="${esc(scope)}"${turnAttr} data-citation-index="${originalIndex}" title="${esc(trCop('compareTooltip'))}">
                <i class="fa-solid fa-code-compare" aria-hidden="true"></i> ${esc(trCop('compareChanges'))}
            </button>`
        : '';
    const downloadBtnHtml = canDownload
        ? `<button type="button" class="btn btn-primary btn-sm" data-citation-action="download" data-citation-scope="${esc(scope)}"${turnAttr} data-citation-index="${originalIndex}" title="${esc(trCop('downloadTooltip'))}">
                <i class="fa-solid fa-download" aria-hidden="true"></i> ${esc(trCop('download'))}
            </button>`
        : '';
    const viewOnlyHtml = viewOnly
        ? `<span class="pb-citation-view-only-pill" title="${esc(trCop('downloadLockedTooltip'))}">
                <i class="fa-solid fa-lock" aria-hidden="true"></i> ${esc(trCop('downloadLockedPill'))}
            </span>`
        : '';

    return `
        <article class="pb-citation-card" data-citation-card-index="${originalIndex}" data-doc-key="${esc(doc.doc_key)}">
            <div class="pb-citation-head">
                <div class="pb-citation-title-wrap">
                    <div class="pb-citation-title" title="${esc(titleText)}">${esc(titleText)}</div>
                    ${showFilename ? `<div class="pb-citation-filename code-font" title="${esc(doc.filename)}">${esc(doc.filename)}</div>` : ''}
                </div>
                <div class="pb-citation-badges">
                    ${doc.version ? `<span class="status-tag info pb-citation-version-pill code-font" title="${esc(trCop('version'))}">${esc(doc.version)}</span>` : ''}
                    <span class="status-tag ${statusMeta.cls} pb-citation-status-badge">${esc(statusMeta.label)}</span>
                </div>
            </div>

            <div class="pb-citation-meta-strip">
                <span class="pb-citation-folder-inline" title="${esc(doc.folder_path || '/')}"><i class="fa-regular fa-folder-open" aria-hidden="true"></i> ${esc(doc.folder_path || '/')}</span>
                <span class="pb-citation-meta-sep" aria-hidden="true">·</span>
                ${renderCitationProvenanceHtml(doc)}
            </div>

            ${(doc.has_changes || doc.is_new_version || doc.change_summary) ? `<div class="pb-citation-changes">${renderCitationChangesHtml(doc)}</div>` : ''}

            ${renderCitationSectionsHtml(doc)}

            <div class="pb-citation-actions">
                ${viewBtnHtml}
                ${diffBtnHtml}
                ${downloadBtnHtml}
                ${viewOnlyHtml}
            </div>
        </article>
    `;
}

function renderVerifiedSourceDocsHtml(rawDocs, scope = 'qa', turnId = '') {
    const docs = Array.isArray(rawDocs) ? rawDocs : [];
    const items = [];
    docs.forEach((raw, originalIndex) => {
        const doc = normalizeSourceDocument(raw, originalIndex);
        if (doc) items.push({ doc, originalIndex });
    });
    if (items.length === 0) return '';

    return `
        <section class="pb-citations-panel" data-citations-scope="${esc(scope)}" aria-label="${esc(trCop('verifiedHeading'))}">
            <div class="pb-citations-panel-head">
                <div class="pb-citations-panel-title">
                    <i class="fa-solid fa-shield-halved" aria-hidden="true"></i>
                    <span>${esc(trCop('verifiedHeading'))} (${items.length})</span>
                </div>
                <span class="status-tag success pb-citations-verified-pill">
                    <i class="fa-solid fa-circle-check" aria-hidden="true"></i> ${esc(trCop('verifiedPill'))}
                </span>
            </div>
            <div class="pb-citations-grid">
                ${items.map(({ doc, originalIndex }) => renderSourceDocumentCardHtml(doc, originalIndex, scope, turnId)).join('')}
            </div>
        </section>
    `;
}

function ensureDocPreviewModal() {
    if (typeof document === 'undefined') return null;
    if (docPreviewModalEl && document.body && document.body.contains(docPreviewModalEl)) {
        return docPreviewModalEl;
    }
    const modal = document.createElement('div');
    modal.id = 'pbDocPreviewModal';
    modal.className = 'pb-doc-preview-modal';
    modal.setAttribute('role', 'dialog');
    modal.setAttribute('aria-modal', 'true');
    modal.setAttribute('aria-hidden', 'true');
    modal.setAttribute('aria-labelledby', 'pbDocPreviewTitle');
    modal.hidden = true;
    modal.innerHTML = `
        <div class="pb-doc-preview-backdrop" data-preview-close></div>
        <div class="pb-doc-preview-dialog" role="document">
            <div class="pb-doc-preview-header">
                <div class="pb-doc-preview-title-wrap">
                    <h2 id="pbDocPreviewTitle" class="pb-doc-preview-title">${esc(trCop('previewTitle'))}</h2>
                    <div id="pbDocPreviewBadges" class="pb-doc-preview-badges"></div>
                </div>
                <div class="pb-doc-preview-header-actions">
                    <a id="pbDocPreviewHubLink" class="btn btn-secondary btn-sm" href="#" target="_self" rel="noopener" data-preview-hub-link hidden>
                        <i class="fa-solid fa-arrow-up-right-from-square" aria-hidden="true"></i> ${esc(trCop('openInHub'))}
                    </a>
                    <button type="button" class="btn btn-secondary btn-sm" data-preview-close aria-label="${esc(trCop('closeAria'))}">
                        <i class="fa-solid fa-xmark" aria-hidden="true"></i> ${esc(trCop('close'))}
                    </button>
                </div>
            </div>
            <div id="pbDocPreviewMeta" class="pb-doc-preview-meta"></div>
            <div id="pbDocPreviewBody" class="pb-doc-preview-body markdown-body"></div>
        </div>
    `;
    modal.addEventListener('click', (event) => {
        const closeTrigger = event.target && event.target.closest ? event.target.closest('[data-preview-close]') : null;
        if (closeTrigger) {
            closeDocPreviewModal();
            return;
        }
        const hubLink = event.target && event.target.closest ? event.target.closest('[data-preview-hub-link]') : null;
        if (hubLink) {
            closeDocPreviewModal();
        }
    });
    document.addEventListener('keydown', (event) => {
        if (event.key === 'Escape' && docPreviewModalEl && !docPreviewModalEl.hidden) {
            closeDocPreviewModal();
        }
    });
    (document.body || document.documentElement).appendChild(modal);
    docPreviewModalEl = modal;
    return modal;
}

function renderDocPreviewViewerMetaHtml(doc) {
    const badges = [];
    badges.push(`<span class="pb-citation-folder-badge"><i class="fa-regular fa-folder-open" aria-hidden="true"></i> ${esc(doc.folder_path || '/')}</span>`);
    if (doc.version) {
        badges.push(`<span class="status-tag info pb-citation-version-pill code-font" title="${esc(trCop('version'))}">${esc(trCop('version'))}: ${esc(doc.version)}</span>`);
    }
    const statusMeta = getCitationStatusMeta(doc.status);
    badges.push(`<span class="status-tag ${statusMeta.cls} pb-citation-status-badge">${esc(statusMeta.label)}</span>`);
    if (doc.doc_key) {
        badges.push(`<span class="status-tag muted code-font">${esc(doc.doc_key)}</span>`);
    }

    const versionHistoryHtml = doc.has_changes && doc.previous_version
        ? `<span class="pb-doc-preview-history">Lịch sử phiên bản: ${esc(doc.previous_version)} → ${esc(doc.version || '')}${doc.version_count > 1 ? ` (${esc(doc.version_count)} phiên bản)` : ''}</span>`
        : `<span class="pb-doc-preview-history">Lịch sử phiên bản: Bản gốc ${esc(doc.version || '—')}${doc.version_count > 1 ? ` (${esc(doc.version_count)} phiên bản)` : ''}</span>`;
    const changeSummaryHtml = doc.change_summary
        ? `<span class="pb-citation-change-summary"><strong>Mô tả thay đổi:</strong> ${esc(doc.change_summary)}</span>`
        : '<span class="pb-citation-change-summary">Mô tả thay đổi: —</span>';

    return {
        badgesHtml: badges.join(''),
        metaHtml: `
            <div class="pb-citation-provenance pb-doc-preview-provenance">
                ${renderCitationProvenanceHtml(doc, { includeApprovedAt: true })}
            </div>
            <div class="pb-citation-changes pb-doc-preview-changes">
                ${renderCitationChangesHtml(doc)}
                ${versionHistoryHtml}
                ${changeSummaryHtml}
            </div>
            ${renderCitationSectionsHtml(doc)}
        `
    };
}

function closeDocPreviewModal() {
    docPreviewRequestId += 1;
    if (!docPreviewModalEl) return;
    docPreviewModalEl.hidden = true;
    docPreviewModalEl.classList.remove('is-open');
    docPreviewModalEl.setAttribute('aria-hidden', 'true');
}

function extractPreviewContent(payload) {
    if (typeof payload === 'string') {
        return { markdown: '', text: payload.trim() };
    }
    if (!payload || typeof payload !== 'object') {
        return { markdown: '', text: '' };
    }
    let markdown = String(
        payload.markdown_content
        || payload.markdown
        || payload.content_markdown
        || payload.rendered_markdown
        || ''
    ).trim();
    let text = String(
        payload.content
        || payload.text
        || payload.document
        || payload.results
        || payload.body
        || ''
    ).trim();
    if (!markdown && !text && Array.isArray(payload.units)) {
        const joined = payload.units
            .map((unit) => (unit && typeof unit === 'object'
                ? String(unit.markdown_text || unit.text || unit.content || unit.markdown || '').trim()
                : String(unit || '').trim()))
            .filter(Boolean)
            .join('\n\n');
        if (joined) markdown = joined;
    }
    if (!markdown && text && /(^|\n)#{1,6}\s|\*\*|```/.test(text)) {
        markdown = text;
        text = '';
    }
    return { markdown, text };
}

async function openDocPreviewModal(doc) {
    const modal = ensureDocPreviewModal();
    if (!modal || !doc) return;
    const reqId = ++docPreviewRequestId;
    const { badgesHtml, metaHtml } = renderDocPreviewViewerMetaHtml(doc);
    const titleEl = modal.querySelector('#pbDocPreviewTitle');
    const badgesEl = modal.querySelector('#pbDocPreviewBadges');
    const metaEl = modal.querySelector('#pbDocPreviewMeta');
    const bodyEl = modal.querySelector('#pbDocPreviewBody');
    const hubLink = modal.querySelector('#pbDocPreviewHubLink');

    if (titleEl) titleEl.textContent = doc.title || doc.filename || doc.doc_key || trCop('previewTitle');
    if (badgesEl) badgesEl.innerHTML = badgesHtml;
    if (metaEl) metaEl.innerHTML = metaHtml;
    if (hubLink) {
        const safeViewUrl = sanitizeCitationUrl(doc.view_url);
        if (safeViewUrl) {
            hubLink.href = safeViewUrl;
            hubLink.hidden = false;
        } else {
            hubLink.href = '#';
            hubLink.hidden = true;
        }
    }
    if (bodyEl) {
        bodyEl.innerHTML = `<div class="placeholder-item"><i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> ${esc(trCop('previewLoading'))}</div>`;
    }

    modal.hidden = false;
    modal.classList.add('is-open');
    modal.setAttribute('aria-hidden', 'false');

    const contentUrl = sanitizeCitationUrl(doc.content_api);
    if (!contentUrl) {
        if (bodyEl && reqId === docPreviewRequestId) {
            bodyEl.innerHTML = `<div class="status-tag warning">${esc(trCop('previewNoUrl'))}</div>`;
        }
        return;
    }

    try {
        const res = await PBWorkbench.apiFetch(contentUrl, {
            method: 'GET',
            credentials: 'same-origin',
            headers: getCitationAuthHeaders({
                'Accept': 'application/json, text/markdown, text/plain'
            })
        });
        if (reqId !== docPreviewRequestId) return;
        if (!res.ok) {
            throw new Error(await PBWorkbench.extractApiError(res, `HTTP ${res.status}`));
        }
        const contentType = String(res.headers?.get('content-type') || '').toLowerCase();
        let payload = null;
        if (contentType.includes('application/json')) {
            payload = await res.json();
        } else {
            payload = { content: await res.text() };
        }
        if (reqId !== docPreviewRequestId) return;
        const { markdown, text } = extractPreviewContent(payload);
        if (!bodyEl) return;
        if (markdown) {
            bodyEl.innerHTML = PBWorkbench.renderSafeMarkdown(markdown);
        } else if (text) {
            bodyEl.innerHTML = `<div class="pb-doc-preview-text">${esc(text).replace(/\n/g, '<br>')}</div>`;
        } else {
            bodyEl.innerHTML = `<div class="placeholder-item">${esc(trCop('previewEmpty'))}</div>`;
        }
    } catch (err) {
        if (reqId !== docPreviewRequestId) return;
        if (bodyEl) {
            bodyEl.innerHTML = `<div class="status-tag danger"><i class="fa-solid fa-circle-exclamation" aria-hidden="true"></i> ${esc(err?.message || 'Không thể tải nội dung tài liệu.')}</div>`;
        }
    }
}

async function downloadCitedDocument(doc) {
    const downloadUrl = sanitizeCitationUrl(doc.download_api);
    if (!downloadUrl) {
        PBWorkbench.showToast('Không có đường dẫn tải xuống hợp lệ cho tài liệu này.', 'error');
        return;
    }
    try {
        const res = await PBWorkbench.apiFetch(downloadUrl, {
            method: 'GET',
            credentials: 'same-origin',
            headers: getCitationAuthHeaders()
        });
        if (!res.ok) {
            throw new Error(await PBWorkbench.extractApiError(res, `Tải xuống thất bại (${res.status})`));
        }
        const blob = await res.blob();
        const objectUrl = URL.createObjectURL(blob);
        const fallbackName = `${doc.doc_key || 'document'}${doc.version ? `_${doc.version}` : ''}`;
        const filename = sanitizeCitationFilename(doc.filename || fallbackName, 'document');
        const a = document.createElement('a');
        a.href = objectUrl;
        a.download = filename;
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(objectUrl), 1500);
        PBWorkbench.showToast(`Đã tải xuống ${filename}.`, 'success', 2600);
    } catch (err) {
        PBWorkbench.showToast(err?.message || 'Không thể tải xuống tài liệu.', 'error');
    }
}

function navigateCitationUrl(rawUrl) {
    const target = sanitizeCitationUrl(rawUrl);
    if (!target) return;
    if (typeof PBWorkbench.navigateTo === 'function') {
        PBWorkbench.navigateTo(target);
        return;
    }
    if (typeof window !== 'undefined' && window.location) {
        window.location.href = target;
    }
}

async function handleCitationActionClick(event) {
    const target = event.target && event.target.closest ? event.target.closest('[data-citation-action]') : null;
    if (!target) return;
    event.preventDefault();
    const action = target.getAttribute('data-citation-action');
    const scope = target.getAttribute('data-citation-scope') || 'qa';
    const turnId = target.getAttribute('data-citation-turn-id') || '';
    const idx = Number(target.getAttribute('data-citation-index'));
    const rawDocs = resolveCitationRawDocs(scope, turnId);
    if (!Number.isInteger(idx) || idx < 0 || idx >= rawDocs.length) return;
    const doc = normalizeSourceDocument(rawDocs[idx], idx);
    if (!doc) return;

    if (action === 'view') {
        if (doc.can_view !== true) {
            PBWorkbench.showToast('Bạn không có quyền xem tài liệu này.', 'warning');
            return;
        }
        await openDocPreviewModal(doc);
    } else if (action === 'diff') {
        if (!(doc.can_diff === true && doc.diff_url)) {
            PBWorkbench.showToast('Bạn không có quyền so sánh phiên bản tài liệu này.', 'warning');
            return;
        }
        navigateCitationUrl(doc.diff_url);
    } else if (action === 'download') {
        if (!(doc.can_download === true && doc.download_api)) {
            PBWorkbench.showToast('Bạn không có quyền tải xuống tài liệu này.', 'warning');
            return;
        }
        await downloadCitedDocument(doc);
    }
}

function normalizeTestcase(raw, idx) {
    if (!raw || typeof raw !== 'object') return null;
    const rawSteps = Array.isArray(raw.steps)
        ? raw.steps
        : (typeof raw.steps === 'string' && raw.steps.trim()
            ? raw.steps.split(/\n+/).map(s => s.trim()).filter(Boolean)
            : []);
    const steps = rawSteps.map((st) => {
        if (typeof st === 'string') return st;
        if (st && typeof st === 'object') {
            const parts = [st.action, st.target_intent || st.target || st.description || st.step].filter(Boolean);
            return parts.join(': ') || 'Thực hiện bước kiểm thử';
        }
        return String(st);
    });

    let expected = String(raw.expected_result || raw.expected || '').trim();
    if (!expected && Array.isArray(raw.expected_oracle_assertions) && raw.expected_oracle_assertions.length) {
        expected = raw.expected_oracle_assertions
            .map(a => `${a.assertion_type || 'assert'}: ${a.expected_value ?? ''}`)
            .join('; ');
    }

    const refs = [];
    if (raw.doc_ref) refs.push(String(raw.doc_ref));
    else if (raw.doc_key) refs.push(`${raw.doc_key}${raw.doc_version ? `@${raw.doc_version}` : ''}`);
    if (raw.source_ref) refs.push(String(raw.source_ref));
    if (raw.file_path) refs.push(String(raw.file_path));
    if (Array.isArray(raw.linked_requirements) && raw.linked_requirements.length) {
        refs.push(...raw.linked_requirements.map(r => String(r)));
    }

    return {
        id: String(raw.id || raw.case_id || raw.intent_id || `TC-${String(idx + 1).padStart(3, '0')}`),
        title: String(raw.title || raw.name || `Testcase #${idx + 1}`),
        priority: String(raw.priority || 'P1').toUpperCase(),
        severity: String(raw.severity || 'medium').toLowerCase(),
        category: String(raw.category || raw.test_type || raw.type || 'Functional'),
        preconditions: Array.isArray(raw.preconditions)
            ? raw.preconditions.map(p => (typeof p === 'string' ? p : (p?.description || p?.type || ''))).filter(Boolean)
            : (raw.preconditions ? [String(raw.preconditions)] : []),
        steps,
        expected_result: expected || String(raw.description || 'Hệ thống xử lý đúng theo đặc tả.'),
        doc_source_ref: refs.filter(Boolean).join(' · ') || '—',
        requirement_id: raw.requirement_id || (Array.isArray(raw.linked_requirements) ? raw.linked_requirements[0] : undefined),
        raw
    };
}

function getPinnedMap() {
    const docKeys = [];
    const docVersions = {};
    state.pinnedDocs.forEach((item) => {
        if (!item?.docKey) return;
        docKeys.push(item.docKey);
        if (item.version && item.version !== 'latest') {
            docVersions[item.docKey] = item.version;
        }
    });
    return { docKeys, docVersions };
}

function pinDocument(docKey, version, title = '', folderPath = '/') {
    const key = String(docKey || '').trim();
    if (!key) return;
    const ver = String(version || 'latest').trim() || 'latest';
    const existingIdx = state.pinnedDocs.findIndex(p => p.docKey === key);
    const entry = {
        docKey: key,
        version: ver,
        title: title || key,
        folderPath: folderPath || '/'
    };
    if (existingIdx >= 0) {
        state.pinnedDocs[existingIdx] = entry;
    } else {
        state.pinnedDocs.push(entry);
    }
    PBWorkbench.showToast(`Đã ghim ${key} @ ${ver} vào Copilot.`, 'success', 2400);
    render();
}

function unpinDocument(docKey) {
    state.pinnedDocs = state.pinnedDocs.filter(p => p.docKey !== docKey);
    render();
}

function clearPinnedDocuments() {
    state.pinnedDocs = [];
    render();
}

function priorityPillClass(prio) {
    const p = String(prio || 'P1').toUpperCase();
    if (p === 'P0') return 'danger';
    if (p === 'P1') return 'warning';
    if (p === 'P2') return 'info';
    return 'success';
}

function severityPillClass(sev) {
    const s = String(sev || 'medium').toLowerCase();
    if (s === 'critical' || s === 'blocker') return 'danger';
    if (s === 'high') return 'warning';
    if (s === 'medium') return 'info';
    return 'muted';
}

function openWorkingSetModal() {
    if (typeof window !== 'undefined' && window.PBDocScopePicker && typeof window.PBDocScopePicker.openModal === 'function') {
        window.PBDocScopePicker.openModal();
        return;
    }
    const headerBtn = document.querySelector('#docScopePickerSlot #btnOpenDocScopePicker');
    if (headerBtn) {
        headerBtn.click();
        return;
    }
    PBWorkbench.showToast('Mở bộ chọn phạm vi tài liệu từ thanh điều hướng trên cùng.', 'info', 2500);
}

function syncBranchOptionsFromHeader() {
    const branchSel = document.getElementById('currentBranch');
    const opts = new Set([getSafeBranch(state.branch)]);
    if (branchSel && branchSel.options) {
        Array.from(branchSel.options).forEach((o) => {
            const val = String(o.value || '').trim();
            if (val && val !== '%' && val !== '*') opts.add(val);
        });
    }
    state.branchOptions = Array.from(opts);
}

async function mountM8Feedback(mountEl, opts = {}) {
    if (!mountEl) return;
    if (!lazyFeedbackPromise) {
        lazyFeedbackPromise = import('./feedback_widget.js').catch(() => null);
    }
    const mod = await lazyFeedbackPromise;
    if (mod && typeof mod.mountFeedbackWidget === 'function') {
        mod.mountFeedbackWidget(mountEl, opts);
    }
}

function resolveMountTarget(container) {
    if (container && container.id === 'pmCopilotRoot') return container;
    if (container) {
        const inner = container.querySelector('#pmCopilotRoot');
        if (inner) return inner;
        return container;
    }
    const byId = document.getElementById('pmCopilotRoot');
    if (byId) return byId;
    return document.getElementById('copilotTab');
}

// =========================================================================
// Data Loaders
// =========================================================================

function getDefaultStreamingEnabled() {
    const s = state.aiSettings;
    if (!s) return true;
    return Boolean(s.ollama_streaming_default || s.streaming_enabled !== false);
}

function abortStream(tabKey) {
    const slice = state[tabKey];
    if (!slice || !slice.abortController) return;
    slice.abortController.abort();
}

function createRenderThrottle(fn, intervalMs = 120) {
    let timerId = null;
    let lastRun = 0;
    let pending = false;

    const run = () => {
        lastRun = Date.now();
        pending = false;
        if (timerId !== null) {
            clearTimeout(timerId);
            timerId = null;
        }
        fn();
    };

    return {
        trigger() {
            const elapsed = Date.now() - lastRun;
            if (elapsed >= intervalMs) {
                run();
            } else if (!pending) {
                pending = true;
                timerId = setTimeout(run, intervalMs - elapsed);
            }
        },
        flush() {
            if (timerId !== null) {
                clearTimeout(timerId);
                timerId = null;
            }
            pending = false;
            fn();
        },
        cancel() {
            if (timerId !== null) {
                clearTimeout(timerId);
                timerId = null;
            }
            pending = false;
        }
    };
}

/**
 * Consume an SSE POST endpoint (`event:` / `data:` frames across arbitrary chunks).
 * Returns `{ fallback: true }` when endpoint is 404/405 or ReadableStream is unavailable.
 */
async function consumeSsePost(url, payload, { signal, onMeta, onDelta, onDone, onError } = {}) {
    const extraAuth = typeof PBWorkbench.getAuthHeaders === 'function'
        ? (PBWorkbench.getAuthHeaders() || {})
        : {};
    const headers = {
        'Content-Type': 'application/json',
        'Accept': 'text/event-stream',
        ...extraAuth
    };

    const res = await PBWorkbench.apiFetch(url, {
        method: 'POST',
        credentials: 'same-origin',
        headers,
        body: JSON.stringify(payload),
        signal
    });

    if (res.status === 404 || res.status === 405) {
        return { fallback: true, status: res.status };
    }

    if (!res.ok) {
        const message = await PBWorkbench.extractApiError(res, `HTTP ${res.status}`);
        const err = new Error(message);
        err.status = res.status;
        throw err;
    }

    const contentType = String(res.headers?.get('content-type') || '').toLowerCase();
    if (contentType.includes('application/json')) {
        const jsonData = await res.json();
        if (typeof onDone === 'function') onDone(jsonData);
        return { fallback: false, done: true, data: jsonData };
    }

    if (!res.body || typeof res.body.getReader !== 'function') {
        return { fallback: true, status: res.status };
    }

    const reader = res.body.getReader();
    const decoder = new TextDecoder('utf-8');
    let buffer = '';
    let currentEvent = 'message';
    let dataLines = [];
    let sawDone = false;
    let sawError = false;

    const dispatchEvent = (evtName, rawData) => {
        let parsed = null;
        try {
            parsed = JSON.parse(rawData);
        } catch (_) {
            parsed = { text: rawData };
        }
        if (evtName === 'meta') {
            if (typeof onMeta === 'function') onMeta(parsed);
        } else if (evtName === 'delta') {
            if (typeof onDelta === 'function') onDelta(parsed);
        } else if (evtName === 'done') {
            sawDone = true;
            if (typeof onDone === 'function') onDone(parsed);
        } else if (evtName === 'error') {
            sawError = true;
            if (typeof onError === 'function') onError(parsed);
            const detail = parsed?.detail || parsed?.error || parsed?.message || 'Streaming error';
            const sseErr = new Error(detail);
            sseErr.ssePayload = parsed;
            throw sseErr;
        }
    };

    const processLine = (rawLine) => {
        const line = rawLine.endsWith('\r') ? rawLine.slice(0, -1) : rawLine;
        if (line === '') {
            if (dataLines.length > 0) {
                const rawData = dataLines.join('\n');
                const evtName = currentEvent || 'message';
                dataLines = [];
                currentEvent = 'message';
                dispatchEvent(evtName, rawData);
            } else {
                currentEvent = 'message';
            }
            return;
        }
        if (line.startsWith(':')) return;
        const colonIdx = line.indexOf(':');
        const field = colonIdx === -1 ? line : line.slice(0, colonIdx);
        let value = colonIdx === -1 ? '' : line.slice(colonIdx + 1);
        if (value.startsWith(' ')) value = value.slice(1);
        if (field === 'event') {
            currentEvent = value.trim() || 'message';
        } else if (field === 'data') {
            dataLines.push(value);
        }
    };

    try {
        while (true) {
            const { value, done } = await reader.read();
            if (done) break;
            buffer += decoder.decode(value, { stream: true });
            let nlIdx;
            while ((nlIdx = buffer.indexOf('\n')) !== -1) {
                const line = buffer.slice(0, nlIdx);
                buffer = buffer.slice(nlIdx + 1);
                processLine(line);
            }
        }
        buffer += decoder.decode();
        if (buffer.length > 0) {
            const remLines = buffer.split('\n');
            for (const remLine of remLines) {
                processLine(remLine);
            }
        }
        if (dataLines.length > 0) {
            processLine('');
        }
        return { fallback: false, done: sawDone };
    } finally {
        if (!sawDone && !sawError) {
            try { await reader.cancel(); } catch (_) {}
        }
        try { reader.releaseLock(); } catch (_) {}
    }
}

async function loadAiSettings() {
    state.aiSettingsLoading = true;
    try {
        let aiSettingsUrl = '/pm/ai-settings?probe_ollama=true';
        const activeProject = getActiveProjectIdForCopilot();
        if (activeProject) {
            aiSettingsUrl += `&project_id=${encodeURIComponent(activeProject)}`;
        }
        const data = await PBWorkbench.apiJson(aiSettingsUrl, { silentAuth: true });
        state.aiSettings = data || null;
        const defaultStream = getDefaultStreamingEnabled();
        if (!state.qa.streamingOverridden) {
            state.qa.useStreaming = defaultStream;
            const qaStreamCb = rootEl?.querySelector('#pcopQaStream');
            if (qaStreamCb) qaStreamCb.checked = defaultStream;
        }
        if (!state.doc.streamingOverridden) {
            state.doc.useStreaming = defaultStream;
            const docStreamCb = rootEl?.querySelector('#pcopDocStream');
            if (docStreamCb) docStreamCb.checked = defaultStream;
        }
        if (!state.qc.streamingOverridden) {
            state.qc.useStreaming = defaultStream;
            const qcStreamCb = rootEl?.querySelector('#pcopQcStream');
            if (qcStreamCb) qcStreamCb.checked = defaultStream;
        }
    } catch (_) {
        // Keep previous or default pill
    } finally {
        state.aiSettingsLoading = false;
        renderTopMetaOnly();
    }
}

function formatTemplateFormatBadge(formatType) {
    const fmt = String(formatType || 'markdown').trim().toLowerCase();
    if (fmt === 'docx') return '[DOCX]';
    if (fmt === 'xlsx') return '[XLSX]';
    if (fmt === 'csv') return '[CSV]';
    if (fmt === 'txt') return '[TXT]';
    return '[MD]';
}

function extensionForTemplateFormat(formatType) {
    const fmt = String(formatType || 'markdown').trim().toLowerCase();
    if (fmt === 'docx') return '.docx';
    if (fmt === 'xlsx') return '.xlsx';
    if (fmt === 'csv') return '.csv';
    if (fmt === 'txt') return '.txt';
    return '.md';
}

function parseContentDispositionFilename(headerVal, fallbackName) {
    const raw = String(headerVal || '').trim();
    if (raw) {
        const starMatch = raw.match(/filename\*\s*=\s*UTF-8''([^;\n]+)/i);
        if (starMatch && starMatch[1]) {
            try {
                return decodeURIComponent(starMatch[1].trim()).replace(/[\\/:*?"<>|]+/g, '_');
            } catch (_) {
                // Fall through to standard filename parsing
            }
        }
        const match = raw.match(/filename\s*=\s*"([^"]+)"|filename\s*=\s*([^;\s]+)/i);
        const extracted = match ? (match[1] || match[2] || '').trim() : '';
        if (extracted) {
            return extracted.replace(/[\\/:*?"<>|]+/g, '_');
        }
    }
    return fallbackName;
}

function formatTemplateOptionLabel(tpl) {
    if (!tpl || typeof tpl !== 'object') return '';
    const fmtBadge = formatTemplateFormatBadge(tpl.format_type);
    const defaultTag = tpl.is_default ? ' [Default]' : '';
    const title = String(tpl.title || tpl.template_key || tpl.id || 'Template').trim();
    return `${fmtBadge}${defaultTag} ${title}`;
}

function findProjectTemplateById(templateId) {
    const id = String(templateId || '').trim();
    if (!id) return null;
    return state.projectTemplates.find(t => String(t?.id || '') === id) || null;
}

function findProjectTemplateByKey(templateKey) {
    const key = String(templateKey || '').trim().toLowerCase();
    if (!key) return null;
    const projectMatch = state.projectTemplates.find(
        t => String(t?.template_key || '').trim().toLowerCase() === key && t.project_id && t.project_id !== '__global__'
    );
    if (projectMatch) return projectMatch;
    return state.projectTemplates.find(
        t => String(t?.template_key || '').trim().toLowerCase() === key
    ) || null;
}

function getQcFilteredTemplates() {
    const allowedFormats = new Set(['xlsx', 'markdown', 'md', 'docx', 'csv']);
    return state.projectTemplates
        .filter((tpl) => {
            if (!tpl || !tpl.id) return false;
            const cat = String(tpl.category || '').trim().toLowerCase();
            const persona = String(tpl.target_persona || '').trim().toLowerCase();
            const fmt = String(tpl.format_type || 'markdown').trim().toLowerCase();
            return cat === 'qc' || persona === 'qc' || allowedFormats.has(fmt);
        })
        .sort((a, b) => {
            const aQc = (String(a.category || '').toLowerCase() === 'qc' || String(a.target_persona || '').toLowerCase() === 'qc') ? 1 : 0;
            const bQc = (String(b.category || '').toLowerCase() === 'qc' || String(b.target_persona || '').toLowerCase() === 'qc') ? 1 : 0;
            if (bQc !== aQc) return bQc - aQc;
            const aDef = a.is_default ? 1 : 0;
            const bDef = b.is_default ? 1 : 0;
            if (bDef !== aDef) return bDef - aDef;
            const aProj = (a.project_id && a.project_id !== '__global__') ? 1 : 0;
            const bProj = (b.project_id && b.project_id !== '__global__') ? 1 : 0;
            if (bProj !== aProj) return bProj - aProj;
            return String(a.title || a.template_key || '').localeCompare(String(b.title || b.template_key || ''));
        });
}

function getCurrentActorName() {
    const acct = PBWorkbench.getAccount();
    return String(acct?.username || acct?.display_name || 'qc_member').trim() || 'qc_member';
}

function navigateToQcCompare() {
    if (typeof PBWorkbench.navigateTo === 'function') {
        PBWorkbench.navigateTo('/app/qa/compare');
    } else if (typeof PBWorkbench.navigate === 'function') {
        PBWorkbench.navigate('/app/qa/compare');
    } else if (typeof window !== 'undefined' && window.location) {
        window.location.href = '/app/qa/compare';
    }
}

async function loadProjectTemplates({ force = false } = {}) {
    const projectId = state.projectId || 'default';
    if (!force && state.templatesCache.has(projectId)) {
        state.projectTemplates = state.templatesCache.get(projectId) || [];
        return state.projectTemplates;
    }

    state.templatesLoading = true;
    try {
        const params = new URLSearchParams({
            project_id: projectId,
            active_only: 'true'
        });
        const data = await PBWorkbench.apiJson(`/templates?${params.toString()}`, { silentAuth: true });
        const rawList = Array.isArray(data?.templates)
            ? data.templates
            : (Array.isArray(data?.items) ? data.items : (Array.isArray(data) ? data : []));
        const normalized = rawList
            .filter(item => item && typeof item === 'object' && item.id)
            .map(item => ({
                ...item,
                id: String(item.id),
                project_id: String(item.project_id || '__global__'),
                template_key: String(item.template_key || ''),
                title: String(item.title || item.template_key || item.id),
                category: String(item.category || 'general').toLowerCase(),
                target_persona: String(item.target_persona || 'ba').toLowerCase(),
                doc_role: String(item.doc_role || 'spec').toLowerCase(),
                format_type: String(item.format_type || 'markdown').toLowerCase(),
                is_builtin: Boolean(item.is_builtin),
                is_default: Boolean(item.is_default),
                is_active: item.is_active !== false
            }));
        state.templatesCache.set(projectId, normalized);
        if ((state.projectId || 'default') === projectId) {
            state.projectTemplates = normalized;
        }
        return normalized;
    } catch (_) {
        // Offline / endpoint unavailable: keep cached list or fall back gracefully to PM_DOC_TEMPLATES
        const cached = state.templatesCache.get(projectId) || [];
        if ((state.projectId || 'default') === projectId) {
            state.projectTemplates = cached;
        }
        return cached;
    } finally {
        state.templatesLoading = false;
    }
}

async function loadSourcesAndDocs() {
    const projectId = state.projectId || 'default';
    const params = new URLSearchParams({ project_id: projectId });

    const [srcRes, docRes, cycleRes] = await Promise.allSettled([
        PBWorkbench.apiJson(`/master/sources?${params.toString()}`, { silentAuth: true }),
        PBWorkbench.apiJson(`/sources/documents?${params.toString()}`, { silentAuth: true }),
        PBWorkbench.apiJson(`/qa/uat/cycles?${params.toString()}`, { silentAuth: true }),
        loadProjectTemplates({ force: true })
    ]);

    if (srcRes.status === 'fulfilled') {
        const rawSources = Array.isArray(srcRes.value?.sources)
            ? srcRes.value.sources
            : (Array.isArray(srcRes.value?.items) ? srcRes.value.items : (Array.isArray(srcRes.value) ? srcRes.value : []));
        state.sourcesList = rawSources
            .map((s) => ({
                source_id: String(s.source_id || s.id || ''),
                name: String(s.name || s.display_name || s.source_id || '')
            }))
            .filter(s => Boolean(s.source_id));
    }

    if (docRes.status === 'fulfilled') {
        const rawDocs = Array.isArray(docRes.value?.documents)
            ? docRes.value.documents
            : (Array.isArray(docRes.value?.items) ? docRes.value.items : (Array.isArray(docRes.value) ? docRes.value : []));
        state.projectDocs = rawDocs.map(normalizeDocItem).filter(Boolean);
        state.projectDocs.forEach((d) => {
            if (d.available_versions.length && d.available_versions[0] !== 'latest') {
                state.docVersionsCache.set(d.doc_key, d.available_versions);
            }
        });
        if (!state.qc.docKey && state.projectDocs.length > 0) {
            state.qc.docKey = state.projectDocs[0].doc_key;
            state.qc.docVersion = state.projectDocs[0].selected_version || '';
        }
    }

    if (cycleRes.status === 'fulfilled') {
        const rawCycles = Array.isArray(cycleRes.value?.cycles)
            ? cycleRes.value.cycles
            : (Array.isArray(cycleRes.value?.items) ? cycleRes.value.items : (Array.isArray(cycleRes.value) ? cycleRes.value : []));
        state.qc.uatCycles = rawCycles;
        if (!state.qc.selectedCycleId && rawCycles.length > 0) {
            state.qc.selectedCycleId = String(rawCycles[0].id || '');
        }
    }

    syncBranchOptionsFromHeader();
    render();
}

async function ensureDocVersionsLoaded(docKey) {
    const key = String(docKey || '').trim();
    if (!key) return [];
    const cached = state.docVersionsCache.get(key);
    if (cached && cached.length > 0 && !(cached.length === 1 && cached[0] === 'latest')) {
        return cached;
    }
    try {
        const params = new URLSearchParams({ project_id: state.projectId || 'default' });
        const data = await PBWorkbench.apiJson(`/sources/documents/${encodeURIComponent(key)}/versions?${params.toString()}`, { silentAuth: true });
        const raw = Array.isArray(data?.versions) ? data.versions : (Array.isArray(data) ? data : []);
        const versions = normalizeVersionsList(raw);
        state.docVersionsCache.set(key, versions);
        return versions;
    } catch (_) {
        return cached || ['latest'];
    }
}

// =========================================================================
// Actions: Unified Search, Tab 1 Q&A, Tab 2 Doc Gen, Tab 3 QC Testcases
// =========================================================================

async function runUnifiedSearch() {
    const q = state.search.query.trim();
    state.search.loading = true;
    state.search.error = '';
    state.search.hasSearched = true;
    state.search.trayOpen = true;
    render();

    const projectId = state.projectId || 'default';
    const branch = getSafeBranch(state.search.branchFilter || state.branch);
    const sourceId = state.search.sourceFilter || null;

    try {
        let data = null;
        let usedFallback = false;

        try {
            const res = await PBWorkbench.apiFetch('/pm/copilot/unified-search', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    project_id: projectId,
                    source_id: sourceId,
                    branch,
                    query: q,
                    limit: 15
                })
            });
            if (res.ok) {
                data = await res.json();
            } else if (res.status === 404 || res.status === 405 || res.status === 501) {
                usedFallback = true;
            } else {
                throw new Error(await PBWorkbench.extractApiError(res, `Unified search failed (${res.status})`));
            }
        } catch (err) {
            if (!usedFallback && err?.status && ![404, 405, 501].includes(err.status)) {
                throw err;
            }
            usedFallback = true;
        }

        if (usedFallback) {
            // Graceful fallback to GET /dms/discover -> POST /dms/discover -> GET /sources/documents
            const qs = new URLSearchParams({ project_id: projectId, query: q, limit: '15' });
            let fallbackRes = await PBWorkbench.apiFetch(`/dms/discover?${qs.toString()}`, { silentAuth: true });
            if (!fallbackRes.ok && (fallbackRes.status === 405 || fallbackRes.status === 404)) {
                fallbackRes = await PBWorkbench.apiFetch('/dms/discover', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ project_id: projectId, query: q, limit: 15 })
                });
            }
            if (fallbackRes.ok) {
                data = await fallbackRes.json();
            } else {
                const docListRes = await PBWorkbench.apiJson(`/sources/documents?project_id=${encodeURIComponent(projectId)}`);
                const allDocs = Array.isArray(docListRes?.documents) ? docListRes.documents : [];
                const filtered = q
                    ? allDocs.filter(d => `${d.title || ''} ${d.doc_key || ''} ${d.folder_path || ''}`.toLowerCase().includes(q.toLowerCase()))
                    : allDocs;
                data = { documents: filtered.slice(0, 15), symbols: [] };
            }
        }

        const rawDocs = Array.isArray(data?.documents)
            ? data.documents
            : (Array.isArray(data?.docs)
                ? data.docs
                : (Array.isArray(data?.matches) ? data.matches : (Array.isArray(data?.results) ? data.results : [])));
        const rawSymbols = Array.isArray(data?.symbols)
            ? data.symbols
            : (Array.isArray(data?.code_symbols)
                ? data.code_symbols
                : (Array.isArray(data?.graph_matches) ? data.graph_matches : (Array.isArray(data?.code_matches) ? data.code_matches : [])));

        state.search.docs = rawDocs.map(normalizeDocItem).filter(Boolean);
        state.search.symbols = rawSymbols.map(normalizeSymbolItem).filter(Boolean);
        state.search.sourceDocs = Array.isArray(data?.source_documents) ? data.source_documents : [];

        // Cache known versions from search hits
        state.search.docs.forEach((d) => {
            if (d.available_versions.length && !(d.available_versions.length === 1 && d.available_versions[0] === 'latest')) {
                state.docVersionsCache.set(d.doc_key, d.available_versions);
            }
        });
    } catch (err) {
        state.search.error = err?.message || 'Không thể tìm kiếm tài liệu và source.';
        state.search.docs = [];
        state.search.symbols = [];
        state.search.sourceDocs = [];
    } finally {
        state.search.loading = false;
        render();
    }
}

function applyResponseToAssistantTurn(turn, data, fallbackText = '') {
    if (!turn) return;
    const finalText = (data?.results !== undefined && data?.results !== null && data?.results !== '')
        ? String(data.results)
        : ((data?.answer !== undefined && data?.answer !== null && data?.answer !== '')
            ? String(data.answer)
            : fallbackText);
    turn.content = finalText;
    turn.originalContent = finalText;
    turn.versions = [finalText];
    turn.activeVersionIdx = 0;
    turn.edited = false;
    turn.citations = Array.isArray(data?.source_documents) ? data.source_documents : (Array.isArray(turn.citations) ? turn.citations : []);
    turn.appliedRules = Array.isArray(data?.applied_learned_rules) ? data.applied_learned_rules : (Array.isArray(turn.appliedRules) ? turn.appliedRules : []);
    turn.providerUsed = String(data?.provider_used || turn.providerUsed || '');
    turn.modelUsed = String(data?.model_used || turn.modelUsed || '');
    turn.refData = {
        ...(turn.refData || {}),
        ...(data && typeof data === 'object' ? data : {}),
        results: finalText
    };
}

function mergeStreamMetaIntoTurn(turn, meta) {
    if (!turn || !meta || typeof meta !== 'object') return;
    if (Array.isArray(meta.source_documents)) turn.citations = meta.source_documents;
    if (Array.isArray(meta.applied_learned_rules)) turn.appliedRules = meta.applied_learned_rules;
    if (meta.provider_used) turn.providerUsed = String(meta.provider_used);
    if (meta.model_used) turn.modelUsed = String(meta.model_used);
    turn.refData = {
        ...(turn.refData || {}),
        ...meta
    };
}

async function runQaAnalysis() {
    if (state.qa.loading || state.qa.rewriteBusyTurnId) return;
    const query = state.qa.prompt.trim();
    if (!query) {
        PBWorkbench.showToast('Vui lòng nhập câu hỏi hoặc yêu cầu phân tích.', 'warning');
        return;
    }

    const wbCtx = PBWorkbench.getContext();
    const { docKeys: pinnedKeys, docVersions } = getPinnedMap();
    const wsDocKeys = state.qa.useWorkingSet && Array.isArray(wbCtx.selectedDocKeys) ? wbCtx.selectedDocKeys : [];
    const effectiveDocKeys = pinnedKeys.length > 0 ? pinnedKeys : (wsDocKeys.length > 0 ? wsDocKeys : null);

    const userTurn = {
        id: generateTurnId('u'),
        role: 'user',
        content: query,
        ts: Date.now()
    };
    const shouldStream = Boolean(state.qa.useStreaming);
    const assistantTurn = {
        id: generateTurnId('a'),
        role: 'assistant',
        content: '',
        originalContent: '',
        versions: [''],
        activeVersionIdx: 0,
        edited: false,
        citations: [],
        refData: {
            results: '',
            provider_used: shouldStream ? 'streaming' : '',
            provider_label: shouldStream ? 'Đang kết nối AI...' : '',
            active_scope: null,
            silent_rag: Boolean(state.aiSettings?.silent_rag)
        },
        appliedRules: [],
        providerUsed: shouldStream ? 'streaming' : '',
        modelUsed: '',
        streaming: shouldStream,
        savedToLearning: false,
        learningFeedbackId: null,
        ts: Date.now()
    };

    state.qa.thread.push(userTurn, assistantTurn);
    const conversationHistory = buildConversationHistoryBefore(state.qa.thread.length - 2);

    const retrievalCfg = clampRetrievalSettings(state.qa);
    const payload = {
        project_id: state.projectId || 'default',
        branch: getSafeBranch(state.search.branchFilter || state.branch),
        source_id: (state.search.sourceFilter || state.sourceId) || null,
        query,
        conversation_history: conversationHistory,
        doc_keys: effectiveDocKeys,
        doc_versions: Object.keys(docVersions).length ? docVersions : undefined,
        include_source_code: Boolean(state.qa.includeSourceCode),
        graph_limit: Number(state.qa.graphLimit) || 24,
        limit: retrievalCfg.limit,
        min_score: retrievalCfg.minScore,
        max_context_tokens: retrievalCfg.maxContextTokens,
        max_chunks_per_doc: retrievalCfg.maxChunksPerDoc > 0 ? retrievalCfg.maxChunksPerDoc : null,
        include_shared_docs: true,
        use_active_working_set: Boolean(state.qa.useWorkingSet),
        working_set_id: state.qa.useWorkingSet ? (wbCtx.workingSetId || null) : null
    };

    let controller = null;
    let throttle = null;
    let accumulatedText = '';
    let streamDone = false;

    state.qa.prompt = '';
    state.qa.loading = true;
    state.qa.streaming = shouldStream;
    state.qa.error = '';
    state.qa.lastQuery = query;
    state.qa.editingTurnId = null;
    state.qa.rewritingTurnId = null;
    state.qa.activeStreamTurnId = assistantTurn.id;
    state.qa.selectedEvidenceTurnId = assistantTurn.id;

    if (shouldStream) {
        controller = new AbortController();
        state.qa.abortController = controller;
    }
    syncLegacyQaResultFromThread();
    render();
    scrollChatThreadToBottom(true);

    try {
        if (shouldStream) {
            throttle = createRenderThrottle(() => {
                updateStreamingTurnMarkdownDom(assistantTurn.id, accumulatedText);
                scrollChatThreadToBottom(false);
            }, 120);

            const sseRes = await consumeSsePost('/pm/search/stream', payload, {
                signal: controller.signal,
                onMeta: (meta) => {
                    if (!meta || typeof meta !== 'object') return;
                    mergeStreamMetaIntoTurn(assistantTurn, meta);
                    assistantTurn.refData.results = accumulatedText;
                    syncLegacyQaResultFromThread();
                    updateStreamingMetaDom('qa');
                },
                onDelta: (delta) => {
                    const chunk = typeof delta?.text === 'string'
                        ? delta.text
                        : (typeof delta === 'string' ? delta : '');
                    if (!chunk) return;
                    accumulatedText += chunk;
                    assistantTurn.content = accumulatedText;
                    assistantTurn.originalContent = accumulatedText;
                    assistantTurn.versions[0] = accumulatedText;
                    if (assistantTurn.refData) assistantTurn.refData.results = accumulatedText;
                    syncLegacyQaResultFromThread();
                    throttle.trigger();
                },
                onDone: (done) => {
                    streamDone = true;
                    throttle?.cancel();
                    applyResponseToAssistantTurn(assistantTurn, done || {}, accumulatedText);
                    syncLegacyQaResultFromThread();
                    updateStreamingMetaDom('qa');
                }
            });

            if (sseRes.fallback) {
                throttle.cancel();
                state.qa.streaming = false;
                assistantTurn.streaming = false;
                state.qa.abortController = null;
                render();
                const data = await PBWorkbench.apiJson('/pm/search', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(payload)
                });
                applyResponseToAssistantTurn(assistantTurn, data || {}, '');
                syncLegacyQaResultFromThread();
            } else if (!streamDone) {
                throttle.flush();
                applyResponseToAssistantTurn(assistantTurn, {}, accumulatedText);
                syncLegacyQaResultFromThread();
            }
        } else {
            const data = await PBWorkbench.apiJson('/pm/search', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload)
            });
            applyResponseToAssistantTurn(assistantTurn, data || {}, '');
            syncLegacyQaResultFromThread();
        }
    } catch (err) {
        throttle?.cancel();
        if (err?.name === 'AbortError' || controller?.signal?.aborted) {
            const partial = accumulatedText || assistantTurn.content || '';
            assistantTurn.content = partial;
            assistantTurn.originalContent = partial;
            assistantTurn.versions = [partial];
            assistantTurn.activeVersionIdx = 0;
            assistantTurn.refData = {
                ...(assistantTurn.refData || {}),
                results: partial,
                stopped_by_user: true
            };
            syncLegacyQaResultFromThread();
            PBWorkbench.showToast(trCop('stoppedToast'), 'info', 2400);
        } else {
            if (!accumulatedText) {
                // Remove empty assistant placeholder so failed turns don't pollute conversation history.
                state.qa.thread = state.qa.thread.filter((t) => t.id !== assistantTurn.id);
                state.qa.prompt = query;
            } else {
                assistantTurn.content = accumulatedText;
                assistantTurn.originalContent = accumulatedText;
                assistantTurn.versions = [accumulatedText];
                assistantTurn.activeVersionIdx = 0;
                assistantTurn.refData = {
                    ...(assistantTurn.refData || {}),
                    results: accumulatedText,
                    truncated: true
                };
            }
            syncLegacyQaResultFromThread();
            state.qa.error = err?.message || 'Không thể thực hiện phân tích Copilot.';
        }
    } finally {
        throttle?.cancel();
        assistantTurn.streaming = false;
        state.qa.loading = false;
        state.qa.streaming = false;
        state.qa.abortController = null;
        state.qa.activeStreamTurnId = null;
        saveQaThreadToStorage();
        render();
        scrollChatThreadToBottom(true);
    }
}

async function runTurnRewrite(turnId) {
    if (state.qa.loading || state.qa.rewriteBusyTurnId) return;
    const turnIdx = state.qa.thread.findIndex((t) => t && t.id === turnId && t.role === 'assistant');
    if (turnIdx < 0) return;
    const turn = state.qa.thread[turnIdx];
    const instruction = String(state.qa.rewriteInput || '').trim();
    if (!instruction) {
        PBWorkbench.showToast(trCop('rewriteEmptyWarn'), 'warning');
        return;
    }

    const wbCtx = PBWorkbench.getContext();
    const { docKeys: pinnedKeys, docVersions } = getPinnedMap();
    const wsDocKeys = state.qa.useWorkingSet && Array.isArray(wbCtx.selectedDocKeys) ? wbCtx.selectedDocKeys : [];
    const effectiveDocKeys = pinnedKeys.length > 0 ? pinnedKeys : (wsDocKeys.length > 0 ? wsDocKeys : null);
    const priorTurns = buildConversationHistoryBefore(turnIdx);
    const prevDraft = String(turn.content || '');
    const prevIdx = turn.activeVersionIdx;

    const retrievalCfg = clampRetrievalSettings(state.qa);
    const payload = {
        project_id: state.projectId || 'default',
        branch: getSafeBranch(state.search.branchFilter || state.branch),
        source_id: (state.search.sourceFilter || state.sourceId) || null,
        query: instruction,
        conversation_history: priorTurns,
        rewrite_draft: prevDraft,
        rewrite_instruction: instruction,
        doc_keys: effectiveDocKeys,
        doc_versions: Object.keys(docVersions).length ? docVersions : undefined,
        include_source_code: Boolean(state.qa.includeSourceCode),
        graph_limit: Number(state.qa.graphLimit) || 24,
        limit: retrievalCfg.limit,
        min_score: retrievalCfg.minScore,
        max_context_tokens: retrievalCfg.maxContextTokens,
        max_chunks_per_doc: retrievalCfg.maxChunksPerDoc > 0 ? retrievalCfg.maxChunksPerDoc : null,
        include_shared_docs: true,
        use_active_working_set: Boolean(state.qa.useWorkingSet),
        working_set_id: state.qa.useWorkingSet ? (wbCtx.workingSetId || null) : null
    };

    const shouldStream = Boolean(state.qa.useStreaming);
    const newVersionIdx = turn.versions.length;
    turn.versions.push('');
    turn.activeVersionIdx = newVersionIdx;
    turn.content = '';
    turn.streaming = shouldStream;

    let controller = null;
    let throttle = null;
    let accumulatedText = '';
    let streamDone = false;

    state.qa.loading = true;
    state.qa.streaming = shouldStream;
    state.qa.rewriteBusyTurnId = turn.id;
    state.qa.activeStreamTurnId = turn.id;
    state.qa.selectedEvidenceTurnId = turn.id;
    state.qa.rewriteError = { ...state.qa.rewriteError, [turn.id]: '' };

    if (shouldStream) {
        controller = new AbortController();
        state.qa.abortController = controller;
    }
    syncLegacyQaResultFromThread();
    render();

    const commitRewriteResult = (data, fallbackText) => {
        const finalText = (data?.results !== undefined && data?.results !== null && data?.results !== '')
            ? String(data.results)
            : ((data?.answer !== undefined && data?.answer !== null && data?.answer !== '')
                ? String(data.answer)
                : fallbackText);
        turn.versions[newVersionIdx] = finalText;
        turn.activeVersionIdx = newVersionIdx;
        turn.content = finalText;
        if (Array.isArray(data?.source_documents) && data.source_documents.length > 0) {
            turn.citations = data.source_documents;
        }
        if (Array.isArray(data?.applied_learned_rules) && data.applied_learned_rules.length > 0) {
            turn.appliedRules = data.applied_learned_rules;
        }
        if (data?.provider_used) turn.providerUsed = String(data.provider_used);
        if (data?.model_used) turn.modelUsed = String(data.model_used);
        turn.refData = {
            ...(turn.refData || {}),
            ...(data && typeof data === 'object' ? data : {}),
            results: finalText,
            stopped_by_user: false
        };
    };

    try {
        if (shouldStream) {
            throttle = createRenderThrottle(() => {
                updateStreamingTurnMarkdownDom(turn.id, accumulatedText);
            }, 120);

            const sseRes = await consumeSsePost('/pm/search/stream', payload, {
                signal: controller.signal,
                onMeta: (meta) => {
                    if (!meta || typeof meta !== 'object') return;
                    mergeStreamMetaIntoTurn(turn, meta);
                    syncLegacyQaResultFromThread();
                    updateStreamingMetaDom('qa', turn.id);
                },
                onDelta: (delta) => {
                    const chunk = typeof delta?.text === 'string'
                        ? delta.text
                        : (typeof delta === 'string' ? delta : '');
                    if (!chunk) return;
                    accumulatedText += chunk;
                    turn.versions[newVersionIdx] = accumulatedText;
                    turn.content = accumulatedText;
                    syncLegacyQaResultFromThread();
                    throttle.trigger();
                },
                onDone: (done) => {
                    streamDone = true;
                    throttle?.cancel();
                    commitRewriteResult(done || {}, accumulatedText);
                    syncLegacyQaResultFromThread();
                    updateStreamingMetaDom('qa', turn.id);
                }
            });

            if (sseRes.fallback) {
                throttle.cancel();
                state.qa.streaming = false;
                turn.streaming = false;
                state.qa.abortController = null;
                render();
                const data = await PBWorkbench.apiJson('/pm/search', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(payload)
                });
                commitRewriteResult(data || {}, '');
                syncLegacyQaResultFromThread();
            } else if (!streamDone) {
                throttle.flush();
                commitRewriteResult({}, accumulatedText);
                syncLegacyQaResultFromThread();
            }
        } else {
            const data = await PBWorkbench.apiJson('/pm/search', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload)
            });
            commitRewriteResult(data || {}, '');
            syncLegacyQaResultFromThread();
        }
        state.qa.rewritingTurnId = null;
        state.qa.rewriteInput = '';
        PBWorkbench.showToast(trCop('rewriteDoneToast', { ver: newVersionIdx + 1 }), 'success', 2800);
    } catch (err) {
        throttle?.cancel();
        if (err?.name === 'AbortError' || controller?.signal?.aborted) {
            if (accumulatedText.trim()) {
                turn.versions[newVersionIdx] = accumulatedText;
                turn.activeVersionIdx = newVersionIdx;
                turn.content = accumulatedText;
                turn.refData = { ...(turn.refData || {}), results: accumulatedText, stopped_by_user: true };
            } else {
                turn.versions.splice(newVersionIdx, 1);
                turn.activeVersionIdx = Math.max(0, Math.min(prevIdx, turn.versions.length - 1));
                turn.content = turn.versions[turn.activeVersionIdx] || '';
            }
            PBWorkbench.showToast(trCop('stoppedToast'), 'info', 2400);
        } else if (!accumulatedText.trim()) {
            turn.versions.splice(newVersionIdx, 1);
            turn.activeVersionIdx = Math.max(0, Math.min(prevIdx, turn.versions.length - 1));
            turn.content = turn.versions[turn.activeVersionIdx] || '';
            state.qa.rewriteError = {
                ...state.qa.rewriteError,
                [turn.id]: err?.message || 'Không thể viết lại câu trả lời.'
            };
        } else {
            turn.versions[newVersionIdx] = accumulatedText;
            turn.activeVersionIdx = newVersionIdx;
            turn.content = accumulatedText;
            turn.refData = { ...(turn.refData || {}), results: accumulatedText, truncated: true };
        }
        syncLegacyQaResultFromThread();
    } finally {
        throttle?.cancel();
        turn.streaming = false;
        state.qa.loading = false;
        state.qa.streaming = false;
        state.qa.rewriteBusyTurnId = null;
        state.qa.activeStreamTurnId = null;
        state.qa.abortController = null;
        saveQaThreadToStorage();
        render();
    }
}

function ensureLearningDialog() {
    if (typeof document === 'undefined') return null;
    if (learningDialogEl && document.body && document.body.contains(learningDialogEl)) {
        return learningDialogEl;
    }
    const dialog = document.createElement('dialog');
    dialog.id = LEARNING_DIALOG_ID;
    dialog.className = 'ges-learning-dialog';
    dialog.setAttribute('closedby', 'any');
    dialog.setAttribute('aria-labelledby', 'gesLearningDialogTitle');

    if (!('closedBy' in HTMLDialogElement.prototype)) {
        let pressedOutside = false;
        const isOutside = (e) => {
            const rect = dialog.getBoundingClientRect();
            return e.clientX < rect.left || e.clientX > rect.right || e.clientY < rect.top || e.clientY > rect.bottom;
        };
        dialog.addEventListener('pointerdown', (e) => {
            pressedOutside = isOutside(e);
        });
        dialog.addEventListener('pointerup', (e) => {
            if (pressedOutside && isOutside(e)) dialog.close();
        });
    }
    dialog.addEventListener('close', () => {
        dialog.returnValue = '';
    });

    (document.body || document.documentElement).appendChild(dialog);
    learningDialogEl = dialog;
    return dialog;
}

function openSaveLearningDialog(turnId) {
    if (!canSubmitLearning()) {
        PBWorkbench.showToast('Vai trò của bạn không có quyền đưa tri thức vào Bộ học AI.', 'warning');
        return;
    }
    const turn = findQaTurn(turnId) || getLatestCompletedAssistantTurn();
    if (!turn || turn.role !== 'assistant' || !String(turn.content || '').trim()) {
        PBWorkbench.showToast(trCop('learningEmptyWarn'), 'warning');
        return;
    }
    const dialog = ensureLearningDialog();
    if (!dialog) return;

    learningDialogTargetTurnId = turn.id;
    const openingUserTurn = state.qa.thread.find((t) => t && t.role === 'user');
    const defaultQuery = String(openingUserTurn?.content || state.qa.lastQuery || '').trim();
    const pairCount = Math.max(1, getQaPairCount());
    const defaultRationale = trCop('learningRationaleDefault', { count: pairCount });
    const isPortalOnly = Boolean(PBWorkbench.isPortalOnly());
    const maxChars = isPortalOnly ? CLIENT_MAX_LEARNING_CHARS : INTERNAL_MAX_LEARNING_CHARS;

    const typeOptions = VALID_LEARNING_FEEDBACK_TYPES.map((ft) => {
        const selected = ft === 'domain_rule' ? ' selected' : '';
        return `<option value="${esc(ft)}"${selected}>${esc(trCop(`fbType_${ft}`))}</option>`;
    }).join('');

    dialog.innerHTML = `
        <div class="ges-learning-dialog-head">
            <h1 id="gesLearningDialogTitle" class="ges-learning-dialog-title">
                <i class="fa-solid fa-graduation-cap" aria-hidden="true"></i>
                ${esc(trCop('learningDialogTitle'))}
            </h1>
            <button type="button" class="btn btn-secondary btn-sm" id="gesLearnCloseBtn" aria-label="${esc(trCop('learningCloseAria'))}">
                <i class="fa-solid fa-xmark" aria-hidden="true"></i>
            </button>
        </div>
        <form id="gesLearnForm" class="ges-learning-dialog-form">
            <div class="form-group">
                <label for="gesLearnQueryInput">${esc(trCop('learningQueryLabel'))}</label>
                <input type="text" id="gesLearnQueryInput" value="${esc(defaultQuery)}" maxlength="2000" autofocus>
            </div>
            <div class="form-group">
                <label for="gesLearnAnswerInput">${esc(trCop('learningAnswerLabel'))} <span class="ges-required-mark">*</span></label>
                <textarea id="gesLearnAnswerInput" rows="7" required maxlength="${maxChars}">${esc(turn.content)}</textarea>
            </div>
            <div class="form-group">
                <label for="gesLearnTypeSelect">${esc(trCop('learningTypeLabel'))}</label>
                <select id="gesLearnTypeSelect">${typeOptions}</select>
            </div>
            <div class="form-group">
                <label for="gesLearnRationaleInput">${esc(trCop('learningRationaleLabel'))}</label>
                <textarea id="gesLearnRationaleInput" rows="2" maxlength="4000">${esc(defaultRationale)}</textarea>
            </div>
            <div class="ges-learning-dialog-actions">
                <button type="button" class="btn btn-secondary" id="gesLearnCancelBtn">${esc(trCop('cancel'))}</button>
                <button type="submit" class="btn btn-primary" id="gesLearnSubmitBtn">
                    <i class="fa-solid fa-circle-check" aria-hidden="true"></i>
                    ${esc(trCop('learningSubmitBtn'))}
                </button>
            </div>
        </form>
    `;

    const closeDialog = () => {
        if (dialog.open) dialog.close();
    };
    dialog.querySelector('#gesLearnCloseBtn')?.addEventListener('click', closeDialog);
    dialog.querySelector('#gesLearnCancelBtn')?.addEventListener('click', closeDialog);

    dialog.querySelector('#gesLearnForm')?.addEventListener('submit', async (event) => {
        event.preventDefault();
        const targetTurn = findQaTurn(learningDialogTargetTurnId);
        if (!targetTurn) {
            closeDialog();
            return;
        }
        const queryText = String(dialog.querySelector('#gesLearnQueryInput')?.value || '').trim();
        const correctionText = String(dialog.querySelector('#gesLearnAnswerInput')?.value || '').trim();
        const feedbackType = String(dialog.querySelector('#gesLearnTypeSelect')?.value || 'domain_rule').trim();
        const rationale = String(dialog.querySelector('#gesLearnRationaleInput')?.value || '').trim();

        if (!correctionText) {
            PBWorkbench.showToast(trCop('learningEmptyWarn'), 'warning');
            return;
        }
        if (isPortalOnly && correctionText.length > CLIENT_MAX_LEARNING_CHARS) {
            PBWorkbench.showToast(`Nội dung tối đa ${CLIENT_MAX_LEARNING_CHARS} ký tự.`, 'warning');
            return;
        }

        const submitBtn = dialog.querySelector('#gesLearnSubmitBtn');
        if (submitBtn) {
            submitBtn.disabled = true;
            submitBtn.textContent = trCop('learningSavingBtn');
        }

        try {
            const firstPin = state.pinnedDocs[0];
            const payload = {
                project_id: state.projectId || 'default',
                source_id: (state.search.sourceFilter || state.sourceId) || '__default__',
                branch: getSafeBranch(state.search.branchFilter || state.branch),
                source_surface: 'copilot',
                feedback_type: VALID_LEARNING_FEEDBACK_TYPES.includes(feedbackType) ? feedbackType : 'domain_rule',
                severity: 'medium',
                query_text: queryText,
                ai_original_answer: String(targetTurn.originalContent || ''),
                ai_provider_used: targetTurn.providerUsed || undefined,
                ai_model_used: targetTurn.modelUsed || undefined,
                user_correction_text: correctionText,
                rationale,
                visibility: isPortalOnly ? 'client_visible' : 'internal'
            };
            if (firstPin?.docKey) {
                payload.doc_key = firstPin.docKey;
                if (firstPin.version && firstPin.version !== 'latest') {
                    payload.doc_version = firstPin.version;
                }
            }

            const data = await PBWorkbench.apiJson('/learning/feedback', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload)
            });

            const fbId = String(data?.id || data?.feedback?.id || 'pending_review');
            targetTurn.savedToLearning = true;
            targetTurn.learningFeedbackId = fbId;
            saveQaThreadToStorage();
            closeDialog();
            render();
            PBWorkbench.showToast(trCop('learningSavedToast', { id: fbId }), 'success', 4800);
        } catch (err) {
            PBWorkbench.showToast(err?.message || 'Không thể lưu vào Bộ học AI.', 'error');
            if (submitBtn) {
                submitBtn.disabled = false;
                submitBtn.textContent = trCop('learningSubmitBtn');
            }
        }
    });

    if (typeof dialog.showModal === 'function') {
        dialog.showModal();
    } else {
        dialog.setAttribute('open', '');
    }
}

function clearQaConversation() {
    abortStream('qa');
    state.qa.prompt = '';
    state.qa.thread = [];
    state.qa.result = null;
    state.qa.error = '';
    state.qa.lastQuery = '';
    state.qa.loading = false;
    state.qa.streaming = false;
    state.qa.abortController = null;
    state.qa.editingTurnId = null;
    state.qa.editingDraft = '';
    state.qa.rewritingTurnId = null;
    state.qa.rewriteInput = '';
    state.qa.rewriteBusyTurnId = null;
    state.qa.rewriteError = {};
    state.qa.activeStreamTurnId = null;
    state.qa.selectedEvidenceTurnId = null;
    state.qa.expandedCodeTurns = {};
    state.qa.codeRepoFilter = {};
    saveQaThreadToStorage();
    render();
}

async function runGeneratePmDoc(options = {}) {
    if (state.doc.loading) return;
    const prompt = state.doc.prompt.trim();
    if (!prompt) {
        PBWorkbench.showToast('Vui lòng nhập yêu cầu tạo tài liệu.', 'warning');
        return;
    }
    const continueText = (options && typeof options.continueFromText === 'string')
        ? options.continueFromText
        : '';
    const isContinuation = Boolean(continueText.trim());

    const wbCtx = PBWorkbench.getContext();
    const { docKeys: pinnedKeys, docVersions } = getPinnedMap();
    const wsDocKeys = state.doc.useWorkingSet && Array.isArray(wbCtx.selectedDocKeys) ? wbCtx.selectedDocKeys : [];
    const effectiveDocKeys = pinnedKeys.length > 0 ? pinnedKeys : (wsDocKeys.length > 0 ? wsDocKeys : null);

    const payload = {
        project_id: state.projectId || 'default',
        branch: getSafeBranch(state.search.branchFilter || state.branch),
        source_id: (state.search.sourceFilter || state.sourceId) || null,
        prompt,
        doc_type: state.doc.templateKey || 'prd',
        template_key: state.doc.templateKey || 'prd',
        doc_keys: effectiveDocKeys,
        doc_versions: Object.keys(docVersions).length ? docVersions : undefined,
        include_source_code: Boolean(state.doc.includeSourceCode),
        include_shared_docs: true,
        use_active_working_set: Boolean(state.doc.useWorkingSet),
        working_set_id: state.doc.useWorkingSet ? (wbCtx.workingSetId || null) : null,
        save_as_doc: Boolean(state.doc.saveAsDoc)
    };
    if (state.doc.templateId) {
        payload.template_id = state.doc.templateId;
    }
    if (isContinuation) {
        payload.continue_from_text = continueText;
    }

    if (state.doc.saveAsDoc) {
        if (state.doc.docKey.trim()) payload.doc_key = state.doc.docKey.trim();
        if (state.doc.title.trim()) payload.title = state.doc.title.trim();
        payload.folder_path = state.doc.folderPath.trim() || '/';
        payload.change_summary = state.doc.changeSummary.trim() || '';
    }

    const shouldStream = Boolean(state.doc.useStreaming);
    const controller = new AbortController();
    let throttle = null;
    let accumulatedText = isContinuation ? continueText : '';
    let streamDone = false;

    state.doc.loading = true;
    state.doc.streaming = shouldStream;
    state.doc.abortController = controller;
    state.doc.error = '';
    state.doc.lastPrompt = prompt;

    if (shouldStream) {
        state.doc.result = {
            ...(isContinuation && state.doc.result ? state.doc.result : {}),
            document: accumulatedText,
            doc_type: state.doc.templateKey || 'prd',
            provider_used: 'streaming',
            provider_label: 'Đang kết nối AI...',
            active_scope: isContinuation ? (state.doc.result?.active_scope || null) : null,
            stopped_by_user: false,
            truncated: false,
            silent_rag: Boolean(state.aiSettings?.silent_rag)
        };
    }
    render();

    try {
        if (shouldStream) {
            throttle = createRenderThrottle(() => {
                updateStreamingMarkdownDom('#pcopDocMarkdownBody', accumulatedText);
            }, 120);

            const sseRes = await consumeSsePost('/pm/generate-doc/stream', payload, {
                signal: controller.signal,
                onMeta: (meta) => {
                    if (!meta || typeof meta !== 'object') return;
                    state.doc.result = {
                        ...(state.doc.result || {}),
                        ...meta,
                        document: accumulatedText
                    };
                    updateStreamingMetaDom('doc');
                },
                onDelta: (delta) => {
                    const chunk = typeof delta?.text === 'string'
                        ? delta.text
                        : (typeof delta === 'string' ? delta : '');
                    if (!chunk) return;
                    accumulatedText += chunk;
                    if (state.doc.result) state.doc.result.document = accumulatedText;
                    throttle.trigger();
                },
                onDone: (done) => {
                    streamDone = true;
                    throttle?.cancel();
                    const finalDoc = (done?.document !== undefined && done?.document !== null && done?.document !== '')
                        ? String(done.document)
                        : ((done?.results !== undefined && done?.results !== null && done?.results !== '')
                            ? String(done.results)
                            : accumulatedText);
                    state.doc.result = {
                        ...(state.doc.result || {}),
                        ...(done || {}),
                        document: finalDoc
                    };
                    updateStreamingMetaDom('doc');
                }
            });

            if (sseRes.fallback) {
                throttle.cancel();
                state.doc.streaming = false;
                state.doc.result = null;
                render();
                const data = await PBWorkbench.apiJson('/pm/generate-doc', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(payload),
                    signal: controller.signal
                });
                state.doc.result = data || {};
            } else if (!streamDone) {
                throttle.flush();
                state.doc.result = {
                    ...(state.doc.result || {}),
                    document: accumulatedText
                };
            }
        } else {
            const data = await PBWorkbench.apiJson('/pm/generate-doc', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload),
                signal: controller.signal
            });
            state.doc.result = data || {};
        }

        if (state.doc.result?.saved_doc) {
            PBWorkbench.showToast('Đã tạo và lưu tài liệu mới vào Document Hub.', 'success', 3500);
            loadSourcesAndDocs();
        }
    } catch (err) {
        throttle?.cancel();
        if (err?.name === 'AbortError' || controller?.signal?.aborted) {
            if (state.doc.result) {
                state.doc.result = {
                    ...state.doc.result,
                    document: accumulatedText || state.doc.result.document || '',
                    stopped_by_user: true
                };
            }
            PBWorkbench.showToast('Đã dừng soạn tài liệu.', 'info', 2400);
        } else {
            if (shouldStream && !accumulatedText) {
                state.doc.result = null;
            } else if (accumulatedText && state.doc.result) {
                state.doc.result = {
                    ...state.doc.result,
                    document: accumulatedText,
                    truncated: true
                };
            }
            state.doc.error = err?.message || 'Không thể tạo tài liệu PM/BA.';
        }
    } finally {
        throttle?.cancel();
        state.doc.loading = false;
        state.doc.streaming = false;
        state.doc.abortController = null;
        render();
    }
}

async function exportDocViaTemplate() {
    const d = state.doc;
    const res = d.result;
    const docMarkdown = String(res?.document ?? res?.results ?? '').trim();
    if (!docMarkdown) {
        PBWorkbench.showToast('Chưa có nội dung tài liệu để xuất theo Template.', 'warning');
        return;
    }

    const applied = res?.template_applied && typeof res.template_applied === 'object' ? res.template_applied : null;
    const matchedByKey = findProjectTemplateByKey(d.templateKey);
    const tplId = String(d.templateId || applied?.id || matchedByKey?.id || '').trim();
    if (!tplId) {
        PBWorkbench.showToast('Vui lòng chọn một Template từ Template Hub để xuất theo định dạng gốc.', 'warning');
        return;
    }

    const tplObj = findProjectTemplateById(tplId) || applied || matchedByKey;
    const fmt = String(tplObj?.format_type || 'markdown').trim().toLowerCase();
    const exportTitle = String(
        d.title.trim()
        || res?.saved_doc?.title
        || res?.title
        || tplObj?.title
        || d.templateKey
        || 'document'
    ).trim();

    d.exportingTemplate = true;
    render();
    try {
        const resp = await PBWorkbench.apiFetch(`/templates/${encodeURIComponent(tplId)}/render-export`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                project_id: state.projectId || 'default',
                title: exportTitle,
                markdown_content: docMarkdown,
                output_format: 'native'
            })
        });
        if (!resp.ok) {
            throw new Error(await PBWorkbench.extractApiError(resp, `Xuất theo Template thất bại (${resp.status})`));
        }

        const safeSlug = exportTitle
            .toLowerCase()
            .replace(/[^a-z0-9_-]+/g, '_')
            .replace(/^[_-]+|[_-]+$/g, '')
            .slice(0, 64) || 'document';
        const fallbackName = `${safeSlug}${extensionForTemplateFormat(fmt)}`;
        const filename = parseContentDispositionFilename(
            resp.headers?.get?.('Content-Disposition') || '',
            fallbackName
        );

        const blob = await resp.blob();
        const objectUrl = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = objectUrl;
        a.download = filename;
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(objectUrl), 1500);
        PBWorkbench.showToast(`Đã xuất tài liệu theo Template (${filename}).`, 'success', 3000);
    } catch (err) {
        PBWorkbench.showToast(err?.message || 'Không thể xuất tài liệu theo Template.', 'error');
    } finally {
        d.exportingTemplate = false;
        render();
    }
}

function formatQcStreamPhaseLabel(phase, stoppedByUser = false) {
    if (stoppedByUser) return 'Đã dừng bởi người dùng';
    const key = String(phase || '').trim().toLowerCase();
    if (key === 'preparing') return 'Đang chuẩn bị ngữ cảnh...';
    if (key === 'retrieving') return 'Đang truy xuất tài liệu & thuật ngữ...';
    if (key === 'rules') return 'Đang áp dụng quy tắc biên & template...';
    if (key === 'generating') return 'AI đang sinh test case...';
    if (key === 'validating') return 'Đang kiểm tra 6 quy tắc chất lượng QC...';
    if (key === 'done') return 'Hoàn tất';
    return key || 'Đang xử lý...';
}

function renderQcStreamPreviewInnerHtml(qc) {
    const pct = Math.max(0, Math.min(100, Math.round(Number(qc.streamProgress || 0))));
    const meta = qc.streamMeta && typeof qc.streamMeta === 'object' ? qc.streamMeta : null;
    const providerTxt = meta?.provider ? getShortProviderLabel(meta.provider) : '';
    const modelTxt = meta?.model && meta.model !== 'none' ? String(meta.model) : '';
    const rulesCount = Number(meta?.boundary_rules_count || 0);
    const phaseLabel = formatQcStreamPhaseLabel(qc.streamPhase, qc.stoppedByUser && !qc.streaming);
    const previewBody = qc.streamText || (qc.streaming ? 'Đang kết nối luồng sinh test case...' : 'Chưa có nội dung sinh ra trước khi dừng.');

    return `
        <div class="pcop-qc-stream-head">
            <div class="pcop-qc-stream-badges">
                <span class="status-tag ${qc.stoppedByUser && !qc.streaming ? 'warning' : 'info'}">
                    <i class="fa-solid ${qc.streaming ? 'fa-spinner fa-spin' : 'fa-circle-pause'}" aria-hidden="true"></i>
                    ${esc(phaseLabel)}
                </span>
                ${providerTxt ? `<span class="status-tag muted">Provider: ${esc(providerTxt)}</span>` : ''}
                ${modelTxt ? `<span class="status-tag muted code-font">${esc(modelTxt)}</span>` : ''}
                ${rulesCount > 0 ? `<span class="status-tag info">${esc(rulesCount)} boundary rules</span>` : ''}
            </div>
            <span class="description-text mono-num" style="margin:0;font-size:0.78rem;font-weight:600;">${pct}%</span>
        </div>
        <div class="pcop-qc-progress-track" role="progressbar" aria-valuenow="${pct}" aria-valuemin="0" aria-valuemax="100" aria-label="Tiến trình sinh test case">
            <div class="pcop-qc-progress-fill${qc.stoppedByUser && !qc.streaming ? ' is-stopped' : ''}" style="width: ${pct}%;"></div>
        </div>
        <pre class="pcop-qc-stream-output code-font">${esc(previewBody)}</pre>
    `;
}

function patchQcStreamPreviewDom() {
    if (!rootEl) return;
    const panelEl = rootEl.querySelector('#pcopQcStreamPreview');
    if (!panelEl) return;
    panelEl.classList.toggle('is-stopped', Boolean(state.qc.stoppedByUser && !state.qc.streaming));
    panelEl.innerHTML = renderQcStreamPreviewInnerHtml(state.qc);
    if (state.qc.streaming) {
        const outEl = panelEl.querySelector('.pcop-qc-stream-output');
        if (outEl) outEl.scrollTop = outEl.scrollHeight;
    }
}

async function runGenerateQcTestcases() {
    const qc = state.qc;
    const wbCtx = PBWorkbench.getContext();
    const { docKeys: pinnedKeys, docVersions } = getPinnedMap();
    const isDiffMode = qc.mode === 'doc_diff';

    if (isDiffMode) {
        if (!qc.docKey.trim() || !qc.fromVersion.trim() || !qc.toVersion.trim()) {
            PBWorkbench.showToast('Vui lòng chọn Tài liệu, phiên bản gốc (From) và phiên bản mới (To).', 'warning');
            return;
        }
    } else if (!qc.docKey.trim() && pinnedKeys.length === 0 && !qc.prompt.trim()) {
        PBWorkbench.showToast('Vui lòng chọn tài liệu, ghim tài liệu ở thanh tìm kiếm, hoặc nhập mô tả yêu cầu.', 'warning');
        return;
    }

    const shouldStream = Boolean(qc.useStreaming) && !isDiffMode;
    const controller = new AbortController();
    let throttle = null;
    let streamDone = false;

    qc.abortController = controller;
    qc.loading = true;
    qc.streaming = shouldStream;
    qc.error = '';
    qc.stoppedByUser = false;
    qc.streamText = '';
    qc.streamPhase = shouldStream ? 'preparing' : '';
    qc.streamProgress = shouldStream ? 5 : 0;
    qc.streamMeta = null;
    render();

    const hydrateQcResult = (rawData) => {
        const resolved = rawData && typeof rawData === 'object' ? rawData : {};
        const rawList = Array.isArray(resolved.testcases)
            ? resolved.testcases
            : (Array.isArray(resolved.cases) ? resolved.cases : (Array.isArray(resolved.items) ? resolved.items : []));
        qc.result = {
            ...resolved,
            testcases: rawList,
            validation: resolved.validation || null,
            model_used: resolved.model_used || '',
            provider_used: resolved.provider_used || '',
            auto_added_count: Number(resolved.auto_added_count ?? resolved.added_count ?? 0)
        };
        qc.testcases = rawList.map(normalizeTestcase).filter(Boolean);
        qc.selectedIndices = new Set(qc.testcases.map((_, idx) => idx));
    };

    try {
        const effectiveDocKey = qc.docKey.trim() || pinnedKeys[0] || undefined;
        const effectiveDocVer = qc.docVersion.trim() || (effectiveDocKey ? docVersions[effectiveDocKey] : undefined) || undefined;
        const effectiveDocKeys = isDiffMode
            ? (effectiveDocKey ? [effectiveDocKey] : undefined)
            : (pinnedKeys.length > 0 ? pinnedKeys : (effectiveDocKey ? [effectiveDocKey] : undefined));
        const effectiveDocVersions = { ...docVersions };
        if (effectiveDocKey && effectiveDocVer && effectiveDocVer !== 'latest') {
            effectiveDocVersions[effectiveDocKey] = effectiveDocVer;
        }

        const payload = {
            project_id: state.projectId || 'default',
            branch: getSafeBranch(state.search.branchFilter || state.branch),
            source_id: (state.search.sourceFilter || state.sourceId) || null,
            mode: isDiffMode ? 'doc_diff' : 'doc_and_source',
            doc_key: effectiveDocKey,
            doc_version: isDiffMode ? undefined : effectiveDocVer,
            doc_keys: effectiveDocKeys,
            doc_versions: Object.keys(effectiveDocVersions).length ? effectiveDocVersions : undefined,
            from_version: isDiffMode ? qc.fromVersion.trim() : undefined,
            to_version: isDiffMode ? qc.toVersion.trim() : undefined,
            prompt: qc.prompt.trim() || undefined,
            include_source_code: Boolean(qc.includeSourceCode),
            use_active_working_set: Boolean(qc.useWorkingSet),
            working_set_id: qc.useWorkingSet ? (wbCtx.workingSetId || null) : null,
            max_cases: Math.max(1, Math.min(100, Number(qc.maxCases) || 15)),
            max_testcases: Math.max(1, Math.min(100, Number(qc.maxCases) || 15)),
            template_id: qc.templateId || undefined
        };

        const runNonStreamingQcRequest = async () => {
            const res = await PBWorkbench.apiFetch('/qa/generate-testcases', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload),
                signal: controller.signal
            });

            if (res.ok) {
                return res.json();
            }
            if (isDiffMode && (res.status === 404 || res.status === 405)) {
                // Graceful fallback to existing diff-to-testcases route
                return PBWorkbench.apiJson('/qa/suggest-testcases-from-diff', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        project_id: payload.project_id,
                        branch: payload.branch,
                        source_id: payload.source_id,
                        doc_key: payload.doc_key,
                        from_version: payload.from_version,
                        to_version: payload.to_version,
                        max_cases: payload.max_cases,
                        use_llm: true
                    }),
                    signal: controller.signal
                });
            }
            throw new Error(await PBWorkbench.extractApiError(res, `Sinh testcase thất bại (${res.status})`));
        };

        let data = null;
        if (shouldStream) {
            throttle = createRenderThrottle(() => {
                patchQcStreamPreviewDom();
            }, 120);

            const sseRes = await consumeSsePost('/qa/generate-testcases/stream', payload, {
                signal: controller.signal,
                onMeta: (meta) => {
                    if (!meta || typeof meta !== 'object') return;
                    qc.streamMeta = {
                        provider: meta.provider || meta.provider_used || '',
                        model: meta.model || meta.model_used || '',
                        boundary_rules_count: Number(meta.boundary_rules_count ?? 0),
                        doc_key: meta.doc_key || '',
                        template_id: meta.template_id || null
                    };
                    if (meta.phase) qc.streamPhase = String(meta.phase);
                    patchQcStreamPreviewDom();
                },
                onDelta: (delta) => {
                    if (delta && typeof delta === 'object') {
                        if (delta.phase) qc.streamPhase = String(delta.phase);
                        if (delta.progress !== undefined && delta.progress !== null) {
                            const nextPct = Number(delta.progress);
                            if (Number.isFinite(nextPct)) {
                                qc.streamProgress = Math.max(qc.streamProgress, Math.min(100, nextPct));
                            }
                        }
                        if (typeof delta.text === 'string' && delta.text) {
                            qc.streamText += delta.text;
                        }
                    } else if (typeof delta === 'string' && delta) {
                        qc.streamText += delta;
                    }
                    throttle.trigger();
                },
                onDone: (done) => {
                    streamDone = true;
                    throttle?.cancel();
                    qc.streamPhase = 'done';
                    qc.streamProgress = 100;
                    data = done && typeof done === 'object' ? done : {};
                    hydrateQcResult(data);
                },
                onError: () => {
                    qc.streamPhase = 'error';
                }
            });

            if (sseRes.fallback) {
                throttle.cancel();
                qc.streaming = false;
                render();
                data = await runNonStreamingQcRequest();
                hydrateQcResult(data);
            } else if (!streamDone) {
                throttle.flush();
                if (sseRes.data) {
                    hydrateQcResult(sseRes.data);
                }
            }
        } else {
            data = await runNonStreamingQcRequest();
            hydrateQcResult(data);
        }

        PBWorkbench.showToast(`Đã sinh ${qc.testcases.length} testcase cho QC.`, 'success', 3000);
    } catch (err) {
        throttle?.cancel();
        if (err?.name === 'AbortError' || controller?.signal?.aborted) {
            qc.stoppedByUser = true;
            qc.error = '';
            PBWorkbench.showToast('Đã dừng sinh test case.', 'info', 2400);
        } else {
            qc.error = err?.message || 'Không thể sinh testcase.';
        }
    } finally {
        throttle?.cancel();
        qc.loading = false;
        qc.streaming = false;
        qc.abortController = null;
        render();
    }
}

async function createQuickUatCycle() {
    const name = state.qc.quickCycleName.trim();
    if (!name) {
        PBWorkbench.showToast('Vui lòng nhập tên UAT Cycle.', 'warning');
        return;
    }
    state.qc.quickCycleSaving = true;
    render();
    try {
        const created = await PBWorkbench.apiJson('/qa/uat/cycles', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                project_id: state.projectId || 'default',
                name,
                title: name,
                release_tag: state.qc.quickCycleTag.trim() || undefined,
                branch: getSafeBranch(state.search.branchFilter || state.branch),
                cycle_type: 'uat',
                doc_key: state.qc.docKey.trim() || undefined,
                doc_version: (state.qc.mode === 'doc_diff' ? state.qc.toVersion : state.qc.docVersion).trim() || undefined
            })
        });
        const newCycle = created?.cycle || created;
        const newId = String(newCycle?.id || '');
        if (newId) {
            state.qc.uatCycles = [newCycle, ...state.qc.uatCycles.filter(c => String(c.id) !== newId)];
            state.qc.selectedCycleId = newId;
        }
        state.qc.quickCycleOpen = false;
        state.qc.quickCycleName = '';
        state.qc.quickCycleTag = '';
        PBWorkbench.showToast(`Đã tạo UAT Cycle "${name}".`, 'success', 2800);
    } catch (err) {
        PBWorkbench.showToast(err?.message || 'Không thể tạo UAT Cycle.', 'error');
    } finally {
        state.qc.quickCycleSaving = false;
        render();
    }
}

function getSelectedTestcases() {
    const qc = state.qc;
    return qc.testcases.filter((_, idx) => qc.selectedIndices.has(idx));
}

async function pushSelectedToUatCycle() {
    const qc = state.qc;
    const chosen = getSelectedTestcases();
    if (chosen.length === 0) {
        PBWorkbench.showToast('Vui lòng chọn ít nhất 1 testcase để đẩy vào UAT Cycle.', 'warning');
        return;
    }
    const cycleId = qc.selectedCycleId;
    if (!cycleId) {
        PBWorkbench.showToast('Vui lòng chọn hoặc tạo mới một UAT Cycle trước.', 'warning');
        return;
    }

    qc.pushingUat = true;
    qc.pushProgressText = `0 / ${chosen.length}`;
    render();

    let pushed = 0;
    try {
        for (const tc of chosen) {
            await PBWorkbench.apiJson(`/qa/uat/cycles/${encodeURIComponent(cycleId)}/executions`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    project_id: state.projectId || 'default',
                    title: tc.title,
                    priority: tc.priority || 'P1',
                    severity: tc.severity || 'medium',
                    test_intent_id: tc.id || undefined,
                    requirement_id: tc.requirement_id || undefined,
                    steps: tc.steps || [],
                    expected_result: tc.expected_result || '',
                    notes: tc.category ? `[${tc.category}] ${tc.doc_source_ref !== '—' ? tc.doc_source_ref : ''}`.trim() : ''
                })
            });
            pushed += 1;
            qc.pushProgressText = `${pushed} / ${chosen.length}`;
            const progEl = rootEl?.querySelector('#pcopPushProgressLabel');
            if (progEl) progEl.textContent = `Đang đẩy ${qc.pushProgressText}...`;
        }
        PBWorkbench.showToast(`Đã đẩy thành công ${pushed} testcase vào UAT Cycle!`, 'success', 4000);
    } catch (err) {
        PBWorkbench.showToast(
            `Đã đẩy ${pushed}/${chosen.length} testcase. Lỗi: ${err?.message || 'Không rõ'}`,
            'error',
            5000
        );
    } finally {
        qc.pushingUat = false;
        qc.pushProgressText = '';
        render();
    }
}

async function exportTestcasesXlsx() {
    const qc = state.qc;
    const chosen = getSelectedTestcases();
    const list = chosen.length > 0 ? chosen : qc.testcases;
    if (list.length === 0) {
        PBWorkbench.showToast('Chưa có testcase để xuất Excel.', 'warning');
        return;
    }

    qc.exportingXlsx = true;
    render();
    try {
        const res = await PBWorkbench.apiFetch('/qa/export-testcases-xlsx', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                project_id: state.projectId || 'default',
                title: qc.docKey ? `Testcases - ${qc.docKey}` : `Testcases - ${state.projectId}`,
                doc_key: qc.docKey || undefined,
                doc_version: (qc.mode === 'doc_diff' ? qc.toVersion : qc.docVersion) || undefined,
                template_id: qc.templateId || undefined,
                testcases: list.map((tc) => ({
                    id: tc.id,
                    title: tc.title,
                    priority: tc.priority,
                    severity: tc.severity,
                    category: tc.category,
                    preconditions: tc.preconditions,
                    steps: tc.steps,
                    expected_result: tc.expected_result,
                    doc_ref: tc.doc_source_ref
                }))
            })
        });
        if (!res.ok) {
            throw new Error(await PBWorkbench.extractApiError(res, `Xuất Excel thất bại (${res.status})`));
        }
        const blob = await res.blob();
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        const safeName = (qc.docKey || state.projectId || 'testcases').replace(/[^a-zA-Z0-9_-]+/g, '_');
        a.download = parseContentDispositionFilename(
            res.headers?.get?.('Content-Disposition') || '',
            `${safeName}_testcases.xlsx`
        );
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(url), 1500);
        PBWorkbench.showToast(`Đã tải xuống ${list.length} testcase (.xlsx).`, 'success', 3000);
    } catch (err) {
        PBWorkbench.showToast(err?.message || 'Không thể tải tệp Excel (.xlsx).', 'error');
    } finally {
        qc.exportingXlsx = false;
        render();
    }
}

async function saveTestcasesAsMemberSet() {
    const qc = state.qc;
    const chosen = getSelectedTestcases();
    const list = chosen.length > 0 ? chosen : qc.testcases;
    if (list.length === 0) {
        PBWorkbench.showToast('Chưa có testcase để lưu thành Member Set.', 'warning');
        return;
    }

    const authorMember = String(qc.saveSetAuthor || getCurrentActorName()).trim();
    if (!authorMember) {
        PBWorkbench.showToast('Vui lòng nhập tên thành viên (author_member).', 'warning');
        return;
    }
    const setTitle = String(
        qc.saveSetTitle || (qc.docKey ? `Testcases - ${qc.docKey}` : `AI Testcases - ${state.projectId}`)
    ).trim();

    qc.savingMemberSet = true;
    render();
    try {
        const saved = await PBWorkbench.apiJson('/qa/testcase-sets', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                project_id: state.projectId || 'default',
                branch: getSafeBranch(state.search.branchFilter || state.branch),
                source_id: (state.search.sourceFilter || state.sourceId) || '__default__',
                title: setTitle,
                author_member: authorMember,
                source_type: 'ai_generated',
                template_id: qc.templateId || undefined,
                source_ref: qc.docKey ? `${qc.docKey}${qc.docVersion ? `@${qc.docVersion}` : ''}` : undefined,
                testcases: list.map((tc) => ({
                    case_id: tc.id,
                    id: tc.id,
                    title: tc.title,
                    priority: tc.priority,
                    severity: tc.severity,
                    category: tc.category,
                    preconditions: tc.preconditions,
                    steps: tc.steps,
                    expected_result: tc.expected_result,
                    doc_ref: tc.doc_source_ref !== '—' ? tc.doc_source_ref : ''
                }))
            })
        });
        const savedSet = saved?.set || saved;
        qc.lastSavedSetId = String(savedSet?.id || '');
        qc.saveSetOpen = false;
        PBWorkbench.showToast(
            `Đã lưu ${list.length} testcase thành Member Set "${setTitle}" (${authorMember}).`,
            'success',
            3800
        );
    } catch (err) {
        PBWorkbench.showToast(err?.message || 'Không thể lưu Member Set.', 'error');
    } finally {
        qc.savingMemberSet = false;
        render();
    }
}

async function copyTestcasesMarkdownGherkin() {
    const chosen = getSelectedTestcases();
    const list = chosen.length > 0 ? chosen : state.qc.testcases;
    if (list.length === 0) {
        PBWorkbench.showToast('Chưa có testcase để sao chép.', 'warning');
        return;
    }

    const lines = [
        `# QC Testcases (${state.projectId}${state.qc.docKey ? ` · ${state.qc.docKey}` : ''})`,
        '',
        '| ID | Priority | Severity | Category | Title | Steps | Expected Result | Ref |',
        '|---|---|---|---|---|---|---|---|'
    ];
    list.forEach((tc) => {
        const clean = (s) => String(s || '').replace(/\|/g, '\\|').replace(/\n+/g, '<br>');
        const stepsStr = tc.steps.map((s, i) => `${i + 1}. ${s}`).join('<br>');
        lines.push(`| ${clean(tc.id)} | ${clean(tc.priority)} | ${clean(tc.severity)} | ${clean(tc.category)} | ${clean(tc.title)} | ${clean(stepsStr)} | ${clean(tc.expected_result)} | ${clean(tc.doc_source_ref)} |`);
    });
    lines.push('', '## Gherkin Scenarios', '', '```gherkin');
    lines.push(`Feature: ${state.qc.docKey || state.projectId} Verification`);
    list.forEach((tc) => {
        lines.push(`  @${tc.priority} @${tc.category.replace(/\s+/g, '_')}`);
        lines.push(`  Scenario: [${tc.id}] ${tc.title}`);
        if (tc.preconditions.length) {
            lines.push(`    Given ${tc.preconditions.join(' and ')}`);
        } else {
            lines.push('    Given the system is in a valid initial state');
        }
        if (tc.steps.length) {
            lines.push(`    When ${tc.steps[0]}`);
            tc.steps.slice(1).forEach((s) => lines.push(`    And ${s}`));
        } else {
            lines.push('    When the user executes the target action');
        }
        lines.push(`    Then ${tc.expected_result}`);
        lines.push('');
    });
    lines.push('```');

    const ok = await copyText(lines.join('\n'));
    if (ok) {
        PBWorkbench.showToast(`Đã sao chép ${list.length} testcase (Markdown + Gherkin).`, 'success', 2800);
    } else {
        PBWorkbench.showToast('Sao chép thất bại: Clipboard không khả dụng', 'error');
    }
}

// =========================================================================
// Rendering Sections
// =========================================================================

function renderAiPillHtml() {
    const s = state.aiSettings;
    if (!s) {
        return `<span class="status-tag info" id="pcopActiveAiPill" title="Trạng thái trợ lý AI nội bộ"><i class="fa-solid fa-microchip" aria-hidden="true"></i> AI nội bộ sẵn sàng</span>`;
    }
    const resolved = s.resolved_provider || 'local_rag';
    const mode = s.provider || 'auto';
    if ((resolved === 'ollama' || mode === 'ollama') && s.ollama_reachable === false) {
        const offlineText = s.fallback_to_local_rag !== false
            ? 'AI nội bộ tạm gián đoạn (vẫn trả lời từ tài liệu dự án)'
            : 'AI nội bộ tạm gián đoạn';
        const tip = `Không thể kết nối tới máy chủ AI nội bộ (${s.ollama_url || 'localhost:11434'}). Hệ thống tự động dự phòng bằng tài liệu dự án.`;
        return `<span class="status-tag warning" id="pcopActiveAiPill" title="${esc(tip)}"><i class="fa-solid fa-triangle-exclamation" aria-hidden="true"></i> ${esc(offlineText)}</span>`;
    }
    const shortResolved = getShortProviderLabel(resolved);
    const cls = resolved === 'local_rag' ? 'info' : 'success';
    const title = `${s.resolved_label || shortResolved}${mode === 'auto' ? ' · Tự động' : ''}`;
    return `<span class="status-tag ${cls}" id="pcopActiveAiPill" title="${esc(title)}"><i class="fa-solid fa-microchip" aria-hidden="true"></i> AI nội bộ sẵn sàng</span>`;
}

function renderSilentRagPillHtml() {
    if (!state.aiSettings?.silent_rag) return '';
    const tip = 'Hệ thống tự động đối chiếu tài liệu và mã nguồn trong nền để trả lời chính xác, không hiển thị đoạn trích thô hay điểm số kỹ thuật.';
    return `
        <span class="status-tag info pcop-silent-rag-pill" id="pcopSilentRagPill" title="${esc(tip)}">
            <i class="fa-solid fa-shield-halved" aria-hidden="true"></i> Tra cứu tài liệu tự động
        </span>
    `;
}

function renderWorkingSetPillHtml() {
    const ctx = PBWorkbench.getContext();
    const selectedCount = Array.isArray(ctx.selectedDocKeys) ? ctx.selectedDocKeys.length : 0;
    const authCount = Number(ctx.authorizedDocsCount || 0);
    const isScoped = Boolean(ctx.workingSetId) || selectedCount > 0;
    const label = isScoped
        ? `Phạm vi tài liệu: ${ctx.workingSetName || 'Tạm thời'} (${selectedCount}/${authCount || selectedCount})`
        : `Phạm vi tài liệu: Tất cả (${authCount} tài liệu)`;

    return `
        <button type="button" id="pcopWorkingSetPill" class="pcop-ws-pill ${isScoped ? 'is-scoped' : ''}" title="Nhấn để chọn phạm vi tài liệu cho câu trả lời">
            <i class="fa-solid ${isScoped ? 'fa-bullseye' : 'fa-layer-group'}" aria-hidden="true"></i>
            <span>${esc(label)}</span>
        </button>
    `;
}

function renderTopMetaOnly() {
    if (!rootEl) return;
    const pillWrap = rootEl.querySelector('#pcopTopPillsSlot');
    if (!pillWrap) return;
    pillWrap.innerHTML = `
        ${renderAiPillHtml()}
        ${renderSilentRagPillHtml()}
        ${renderWorkingSetPillHtml()}
        ${renderAiSettingsLinkHtml()}
    `;
    pillWrap.querySelector('#pcopWorkingSetPill')?.addEventListener('click', openWorkingSetModal);
}

function renderSearchTrayHtml() {
    const s = state.search;
    if (!s.trayOpen) return '';

    if (s.loading) {
        return `
            <div class="pcop-search-tray">
                <div class="placeholder-item"><i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> Đang tìm tài liệu, phiên bản và mã nguồn...</div>
            </div>
        `;
    }

    if (s.error) {
        return `
            <div class="pcop-search-tray">
                <div class="status-tag danger">${esc(s.error)}</div>
            </div>
        `;
    }

    const docsHtml = s.docs.length === 0
        ? `<div class="placeholder-item" style="font-size:0.8rem;">Không tìm thấy tài liệu phù hợp.</div>`
        : s.docs.map((doc, idx) => {
            const verOpts = doc.available_versions.map((v) => {
                const sel = v === doc.selected_version ? ' selected' : '';
                return `<option value="${esc(v)}"${sel}>${esc(v)}</option>`;
            }).join('');
            const isPinned = state.pinnedDocs.some(p => p.docKey === doc.doc_key);
            return `
                <div class="pcop-result-card ${isPinned ? 'is-pinned' : ''}">
                    <div class="pcop-result-main">
                        <div class="pcop-result-title">
                            <span>${esc(doc.title)}</span>
                            ${doc.doc_role ? `<span class="status-tag muted">${esc(doc.doc_role)}</span>` : ''}
                        </div>
                        <div class="pcop-result-meta">
                            <span class="code-font">${esc(doc.doc_key)}</span>
                            <span><i class="fa-regular fa-folder-open" aria-hidden="true"></i> ${esc(doc.folder_path)}</span>
                        </div>
                        ${doc.snippet ? `<div class="pcop-result-snippet">${esc(doc.snippet.slice(0, 160))}</div>` : ''}
                    </div>
                    <div class="pcop-result-actions">
                        <select class="pcop-ver-select code-font" data-doc-ver-idx="${idx}" aria-label="Phiên bản của ${esc(doc.doc_key)}">
                            ${verOpts}
                        </select>
                        <button type="button" class="btn btn-secondary btn-sm" data-pin-doc-idx="${idx}">
                            <i class="fa-solid fa-thumbtack" aria-hidden="true"></i> ${isPinned ? 'Cập nhật ghim' : '+ Ghim vào Copilot'}
                        </button>
                        <button type="button" class="btn btn-primary btn-sm" data-jump-qc-idx="${idx}">
                            <i class="fa-solid fa-flask-vial" aria-hidden="true"></i> Sinh Testcase
                        </button>
                    </div>
                </div>
            `;
        }).join('');

    const symbolsHtml = s.symbols.length === 0
        ? `<div class="placeholder-item" style="font-size:0.8rem;">Không tìm thấy symbol source code tương ứng.</div>`
        : s.symbols.map((sym, idx) => `
            <div class="pcop-result-card">
                <div class="pcop-result-main">
                    <div class="pcop-result-title">
                        <span class="code-font">${esc(sym.name)}</span>
                        <span class="status-tag info">${esc(sym.kind)}</span>
                    </div>
                    <div class="pcop-result-meta">
                        ${sym.file_path ? `<span class="code-font"><i class="fa-regular fa-file-code" aria-hidden="true"></i> ${esc(sym.file_path)}</span>` : ''}
                        ${sym.source_id ? `<span class="status-tag muted">${esc(sym.source_id)}${sym.branch ? `:${esc(sym.branch)}` : ''}</span>` : ''}
                    </div>
                </div>
                <div class="pcop-result-actions">
                    <button type="button" class="btn btn-secondary btn-sm" data-insert-sym-idx="${idx}">
                        <i class="fa-solid fa-plus" aria-hidden="true"></i> + Đưa vào câu hỏi
                    </button>
                </div>
            </div>
        `).join('');

    return `
        <div class="pcop-search-tray">
            <div class="pcop-tray-header">
                <span class="pcop-tray-summary">
                    Kết quả tìm kiếm: <strong>${s.docs.length}</strong> tài liệu · <strong>${s.symbols.length}</strong> symbol source
                </span>
                <button type="button" class="btn btn-secondary btn-sm" id="pcopCloseTrayBtn">
                    <i class="fa-solid fa-chevron-up" aria-hidden="true"></i> Thu gọn
                </button>
            </div>
            <div class="pcop-tray-grid">
                <div class="pcop-tray-col">
                    <div class="pcop-tray-col-title"><i class="fa-solid fa-file-lines" aria-hidden="true"></i> Tài liệu &amp; Phiên bản</div>
                    <div class="pcop-tray-list">${docsHtml}</div>
                </div>
                <div class="pcop-tray-col">
                    <div class="pcop-tray-col-title"><i class="fa-solid fa-code" aria-hidden="true"></i> Source Code / Graph Symbols</div>
                    <div class="pcop-tray-list">${symbolsHtml}</div>
                </div>
            </div>
            ${renderVerifiedSourceDocsHtml(s.sourceDocs, 'search')}
        </div>
    `;
}

function renderPinnedChipsBarHtml() {
    if (state.pinnedDocs.length === 0) {
        return '';
    }

    const chips = state.pinnedDocs.map((p) => `
        <span class="pcop-pin-chip" title="${esc(p.title)} (${esc(p.folderPath)})">
            <i class="fa-regular fa-file-lines" aria-hidden="true"></i>
            <span class="code-font">${esc(p.docKey)} @ ${esc(p.version)}</span>
            <button type="button" class="pcop-pin-remove" data-unpin-key="${esc(p.docKey)}" aria-label="Bỏ ghim ${esc(p.docKey)}">×</button>
        </span>
    `).join('');

    return `
        <div class="pcop-pinned-bar">
            <span class="pcop-pinned-label"><i class="fa-solid fa-thumbtack" aria-hidden="true"></i> Đang ghim (${state.pinnedDocs.length}):</span>
            <div class="pcop-pinned-chips">${chips}</div>
            <button type="button" class="btn btn-secondary btn-sm" id="pcopClearPinsBtn">Xóa tất cả</button>
        </div>
    `;
}

function renderScopeSummaryHtml(activeScope) {
    const parts = [];
    if (state.pinnedDocs.length > 0) {
        parts.push(`Pinned Docs: ${state.pinnedDocs.map(p => `${p.docKey}@${p.version}`).join(', ')}`);
    }
    if (activeScope && typeof activeScope === 'object') {
        if (activeScope.working_set_name) {
            parts.push(`Phạm vi tài liệu: ${activeScope.working_set_name}`);
        } else if (activeScope.mode) {
            parts.push(`Phạm vi: ${activeScope.mode}`);
        }
        if (Array.isArray(activeScope.allowed_doc_keys) && activeScope.allowed_doc_keys.length > 0 && state.pinnedDocs.length === 0) {
            parts.push(`${activeScope.allowed_doc_keys.length} tài liệu được lọc`);
        }
    }
    if (parts.length === 0) parts.push('Toàn bộ tài liệu được cấp quyền');
    return `<span class="status-tag muted"><i class="fa-solid fa-filter" aria-hidden="true"></i> ${esc(parts.join(' · '))}</span>`;
}

function formatSymbolLocation(g) {
    if (!g || typeof g !== 'object') return '';
    const rawLoc = String(g.source_location || '').trim();
    if (rawLoc) {
        const rangeMatch = rawLoc.match(/^(\d+)\s*[:\-]\s*(\d+)$/);
        if (rangeMatch) {
            const start = Number(rangeMatch[1]);
            const end = Number(rangeMatch[2]);
            if (start > 0 && end > 0) {
                return end > start ? `L${start}-L${end}` : `L${start}`;
            }
            if (start > 0) return `L${start}`;
            return '';
        }
        if (/^\d+$/.test(rawLoc)) {
            return Number(rawLoc) > 0 ? `L${rawLoc}` : '';
        }
        return rawLoc;
    }
    const start = Number(g.start_line || 0);
    const end = Number(g.end_line || 0);
    if (start > 0 && end > start) return `L${start}-L${end}`;
    if (start > 0) return `L${start}`;
    return '';
}

function getTurnGraphMatches(turnId) {
    if (turnId === 'doc_result') {
        const docRes = state.doc.result;
        if (!docRes) return [];
        if (Array.isArray(docRes.graph_matches)) return docRes.graph_matches;
        if (Array.isArray(docRes.source_symbols)) return docRes.source_symbols;
        return [];
    }
    const turn = turnId ? findQaTurn(turnId) : null;
    const res = turn?.refData || (turnId ? null : state.qa.result);
    if (!res) return [];
    if (Array.isArray(res.graph_matches)) return res.graph_matches;
    if (Array.isArray(res.source_symbols)) return res.source_symbols;
    return [];
}

function renderCodeSymbolsPanelHtml(graphMatches, turnId = '') {
    const matches = Array.isArray(graphMatches) ? graphMatches : [];
    if (matches.length === 0) {
        return `<div class="placeholder-item" style="font-size:0.8rem;">${esc(trCop('codeEmptyAll'))}</div>`;
    }

    const repoCountMap = new Map();
    for (const g of matches) {
        const repoId = String(g?.source_id || '').trim();
        if (!repoId) continue;
        repoCountMap.set(repoId, (repoCountMap.get(repoId) || 0) + 1);
    }
    const repoEntries = Array.from(repoCountMap.entries()).sort((a, b) => {
        if (b[1] !== a[1]) return b[1] - a[1];
        return a[0].localeCompare(b[0]);
    });

    let activeRepo = turnId && state.qa.codeRepoFilter ? String(state.qa.codeRepoFilter[turnId] || '') : '';
    if (activeRepo && !repoCountMap.has(activeRepo)) {
        activeRepo = '';
    }

    const repoChipsHtml = repoEntries.length >= 2
        ? `
            <div class="pcop-code-repo-chips" role="group" aria-label="${esc(trCop('codeRepoFilterAria'))}">
                <button type="button" class="pcop-code-repo-chip${!activeRepo ? ' is-active' : ''}" data-pcop-action="code-repo-filter" data-turn-id="${esc(turnId)}" data-repo-id="" aria-pressed="${!activeRepo ? 'true' : 'false'}">
                    <span>${esc(trCop('codeRepoAll'))}</span>
                    <span class="pcop-code-repo-count mono-num">(${matches.length})</span>
                </button>
                ${repoEntries.map(([repo, count]) => `
                    <button type="button" class="pcop-code-repo-chip${activeRepo === repo ? ' is-active' : ''}" data-pcop-action="code-repo-filter" data-turn-id="${esc(turnId)}" data-repo-id="${esc(repo)}" aria-pressed="${activeRepo === repo ? 'true' : 'false'}">
                        <span class="code-font">${esc(repo)}</span>
                        <span class="pcop-code-repo-count mono-num">(${count})</span>
                    </button>
                `).join('')}
            </div>
        `
        : '';

    const filteredMatches = activeRepo
        ? matches.filter((g) => String(g?.source_id || '').trim() === activeRepo)
        : matches;

    const isExpanded = Boolean(turnId && state.qa.expandedCodeTurns && state.qa.expandedCodeTurns[turnId]);
    const totalFiltered = filteredMatches.length;
    const visibleMatches = isExpanded ? filteredMatches : filteredMatches.slice(0, CODE_SYMBOLS_PREVIEW_LIMIT);

    const listHtml = visibleMatches.length === 0
        ? `<div class="placeholder-item" style="font-size:0.8rem;">${esc(trCop('codeEmptyRepo'))}</div>`
        : visibleMatches.map((g) => {
            const name = g.qualified_name || g.label || g.name || g.id || 'Symbol';
            const filePath = String(g.source_file || g.file_path || '').trim();
            const loc = formatSymbolLocation(g);
            const kind = g.kind || g.type || 'symbol';
            const repoId = String(g.source_id || '').trim();
            const sigRaw = String(g.signature || '').trim();
            const sigDisplay = sigRaw ? (sigRaw.length > 180 ? `${sigRaw.slice(0, 180)}…` : sigRaw) : '';
            const docRaw = String(g.docstring || '').trim();
            const docDisplay = (docRaw && docRaw !== sigRaw)
                ? (docRaw.length > 160 ? `${docRaw.slice(0, 160)}…` : docRaw)
                : '';

            return `
                <div class="pcop-cite-item">
                    <div class="pcop-cite-head">
                        <span class="pcop-cite-name code-font"><strong>${esc(name)}</strong></span>
                        <div class="pcop-cite-tags">
                            <span class="status-tag info">${esc(kind)}</span>
                            ${repoId ? `<span class="status-tag muted code-font">${esc(repoId)}</span>` : ''}
                        </div>
                    </div>
                    ${(filePath || loc) ? `
                        <div class="pcop-cite-meta code-font">
                            ${filePath ? `<span class="pcop-cite-file">${esc(filePath)}</span>` : ''}
                            ${(filePath && loc) ? `<span class="pcop-cite-loc-sep" aria-hidden="true"> · </span>` : ''}
                            ${loc ? `<span class="pcop-cite-loc">${esc(loc)}</span>` : ''}
                        </div>
                    ` : ''}
                    ${sigDisplay ? `<div class="pcop-cite-text code-font">${esc(sigDisplay)}</div>` : ''}
                    ${docDisplay ? `<div class="pcop-cite-doc">${esc(docDisplay)}</div>` : ''}
                </div>
            `;
        }).join('');

    const expandRowHtml = totalFiltered > CODE_SYMBOLS_PREVIEW_LIMIT
        ? `
            <div class="pcop-code-expand-row">
                <button type="button" class="pcop-code-expand-btn" data-pcop-action="toggle-code-expand" data-turn-id="${esc(turnId)}" aria-expanded="${isExpanded ? 'true' : 'false'}">
                    <i class="fa-solid ${isExpanded ? 'fa-chevron-up' : 'fa-chevron-down'}" aria-hidden="true"></i>
                    <span>${esc(isExpanded
                        ? trCop('codeCollapseBtn', { limit: CODE_SYMBOLS_PREVIEW_LIMIT })
                        : trCop('codeShowAllBtn', { count: totalFiltered }))}</span>
                </button>
            </div>
        `
        : '';

    return `
        ${repoChipsHtml}
        <div class="pcop-code-symbols-list">${listHtml}</div>
        ${expandRowHtml}
    `;
}

function updateTurnCodeSymbolsPanelDom(turnId) {
    if (!rootEl || !turnId) return false;
    const panels = rootEl.querySelectorAll('[data-code-symbols-panel]');
    let target = null;
    for (const node of panels) {
        if (node.getAttribute('data-code-symbols-panel') === turnId) {
            target = node;
            break;
        }
    }
    if (!target) return false;
    const matches = getTurnGraphMatches(turnId);
    target.innerHTML = renderCodeSymbolsPanelHtml(matches, turnId);
    return true;
}

function renderCitationsHtml(res, { turnId = '', isLatest = true, filterTab = 'all', openInEvidencePane = false } = {}) {
    const rawMems = Array.isArray(res?.referenced_docs)
        ? res.referenced_docs
        : (Array.isArray(res?.source_memories) ? res.source_memories : []);
    const graphMatches = Array.isArray(res?.graph_matches)
        ? res.graph_matches
        : (Array.isArray(res?.source_symbols) ? res.source_symbols : []);
    const crossRels = Array.isArray(res?.cross_source_relations) ? res.cross_source_relations : [];

    const showDocsTab = filterTab === 'all' || filterTab === 'docs';
    const showCodeTab = filterTab === 'all' || filterTab === 'code';
    const showCrossTab = filterTab === 'all' || filterTab === 'code';

    const docsBody = rawMems.length === 0
        ? `<div class="placeholder-item" style="font-size:0.8rem;">Không có trích dẫn tài liệu trực tiếp.</div>`
        : rawMems.map((m) => {
            const title = m.title || m.doc_key || m.primary_sector || 'Document / Memory';
            const ver = m.version || m.doc_version || '';
            const excerpt = String(m.snippet || m.content || m.summary || '').trim();
            const metaParts = [
                m.doc_key ? `${m.doc_key}${ver ? `@${ver}` : ''}` : '',
                m.source_id ? `source:${m.source_id}` : '',
                typeof m.score === 'number' ? `score:${m.score.toFixed(2)}` : ''
            ].filter(Boolean);
            return `
                <div class="pcop-cite-item">
                    <div class="pcop-cite-head">
                        <strong>${esc(title)}</strong>
                        <div class="pcop-cite-tags">
                            ${metaParts.map(t => `<span class="status-tag info code-font">${esc(t)}</span>`).join('')}
                        </div>
                    </div>
                    ${excerpt ? `<div class="pcop-cite-text">${esc(excerpt.slice(0, 260))}${excerpt.length > 260 ? '…' : ''}</div>` : ''}
                </div>
            `;
        }).join('');

    const crossBody = crossRels.length === 0
        ? `<div class="placeholder-item" style="font-size:0.8rem;">Không có liên kết cross-source cho truy vấn này.</div>`
        : crossRels.map((r) => {
            const from = r.source_name || r.source_id || r.from_source || r.source || 'source';
            const rel = r.relation_type || r.relation || 'relates_to';
            const to = r.target_name || r.target_id || r.to_source || r.target || 'target';
            const note = r.description || r.summary || '';
            return `
                <div class="pcop-cite-item">
                    <div class="pcop-cite-head">
                        <span class="code-font">${esc(from)}</span>
                        <span class="status-tag warning">${esc(rel)}</span>
                        <span class="code-font">${esc(to)}</span>
                    </div>
                    ${note ? `<div class="pcop-cite-text">${esc(note)}</div>` : ''}
                </div>
            `;
        }).join('');

    const silentRag = Boolean(state.aiSettings?.silent_rag || res?.silent_rag);
    const hideEmptyDocsInPane = openInEvidencePane && rawMems.length === 0;
    const shouldHideDocsSection = !showDocsTab || hideEmptyDocsInPane || (!isLatest && rawMems.length === 0);
    const docsSectionHtml = silentRag ? '' : (shouldHideDocsSection
        ? ''
        : `
            <details class="pcop-accordion" ${((isLatest || openInEvidencePane) && rawMems.length > 0) ? 'open' : ''}>
                <summary>
                    <span><i class="fa-solid fa-file-lines" aria-hidden="true"></i> Tài liệu &amp; Phiên bản đã tham chiếu</span>
                    <span class="status-tag info mono-num">${rawMems.length}</span>
                </summary>
                <div class="pcop-accordion-body">${docsBody}</div>
            </details>`);

    const hasUserCodeInteraction = Boolean(
        turnId && (
            (state.qa.codeRepoFilter && state.qa.codeRepoFilter[turnId])
            || (state.qa.expandedCodeTurns && state.qa.expandedCodeTurns[turnId])
        )
    );
    const openCodeAccordion = (filterTab === 'code' && graphMatches.length > 0)
        || (openInEvidencePane && graphMatches.length > 0)
        || (isLatest && graphMatches.length > 0)
        || (hasUserCodeInteraction && graphMatches.length > 0);
    const showCodeSection = showCodeTab && (openInEvidencePane ? graphMatches.length > 0 : (isLatest || graphMatches.length > 0));

    const codeSectionHtml = showCodeSection
        ? `
            <details class="pcop-accordion pcop-code-accordion" ${openCodeAccordion ? 'open' : ''}>
                <summary>
                    <span><i class="fa-solid fa-code" aria-hidden="true"></i> Source Code &amp; Graph Symbols</span>
                    <span class="status-tag info mono-num">${graphMatches.length}</span>
                </summary>
                <div class="pcop-accordion-body">
                    <div class="pcop-code-symbols-panel" data-code-symbols-panel="${esc(turnId)}">
                        ${renderCodeSymbolsPanelHtml(graphMatches, turnId)}
                    </div>
                </div>
            </details>`
        : '';

    const crossSectionHtml = (showCrossTab && crossRels.length > 0)
        ? `
            <details class="pcop-accordion" ${openInEvidencePane && filterTab === 'code' && graphMatches.length === 0 ? 'open' : ''}>
                <summary>
                    <span><i class="fa-solid fa-diagram-project" aria-hidden="true"></i> Liên kết Cross-Source</span>
                    <span class="status-tag muted mono-num">${crossRels.length}</span>
                </summary>
                <div class="pcop-accordion-body">${crossBody}</div>
            </details>`
        : '';

    if (!docsSectionHtml && !codeSectionHtml && !crossSectionHtml) return '';

    return `
        <div class="pcop-citations-stack">
            ${docsSectionHtml}
            ${codeSectionHtml}
            ${crossSectionHtml}
        </div>
    `;
}

function renderTemplateAppliedBadgeHtml(templateApplied) {
    if (!templateApplied) return '';
    if (typeof templateApplied === 'string') {
        const label = templateApplied.trim();
        if (!label) return '';
        return `
            <span class="status-tag info" title="Template áp dụng">
                <i class="fa-solid fa-file-contract" aria-hidden="true"></i>
                Template: ${esc(label)}
            </span>
        `;
    }
    if (typeof templateApplied === 'object') {
        const title = String(templateApplied.title || templateApplied.template_key || templateApplied.id || '').trim();
        if (!title) return '';
        const fmtBadge = templateApplied.format_type ? ` ${formatTemplateFormatBadge(templateApplied.format_type)}` : '';
        const verTag = templateApplied.version ? ` v${templateApplied.version}` : '';
        return `
            <span class="status-tag info" title="Template áp dụng">
                <i class="fa-solid fa-file-contract" aria-hidden="true"></i>
                Template: ${esc(title)}${esc(fmtBadge)}${esc(verTag)}
            </span>
        `;
    }
    return '';
}

function renderAnswerBadgesHtml(res, { streaming = false, docType = '' } = {}) {
    if (!res) return '';
    const providerBadgeText = res.provider_label
        || (res.provider_used === 'streaming'
            ? 'Đang kết nối AI...'
            : `${res.provider_used || 'AI'}${res.model_used ? ` / ${res.model_used}` : ''}`);
    const providerCls = res.provider_used === 'local_rag' || res.provider_used === 'streaming' ? 'info' : 'success';
    return `
        <span class="status-tag ${providerCls}">
            <i class="fa-solid fa-robot" aria-hidden="true"></i>
            ${esc(providerBadgeText)}
        </span>
        ${docType ? `<span class="status-tag muted">${esc(docType)}</span>` : ''}
        ${renderTemplateAppliedBadgeHtml(res.template_applied)}
        ${streaming ? `<span class="pcop-stream-pill"><span class="pcop-stream-dot" aria-hidden="true"></span> Đang hiển thị dần...</span>` : ''}
        ${Number(res.continuations_used || 0) > 0 ? `<span class="status-tag info mono-num">Nối tiếp x${esc(res.continuations_used)}</span>` : ''}
        ${res.stopped_by_user ? `<span class="status-tag warning">Đã dừng</span>` : ''}
        ${!streaming && !res.stopped_by_user && res.truncated ? `<span class="status-tag warning">Còn dang dở</span>` : ''}
        ${typeof res.elapsed_ms === 'number' ? `<span class="status-tag muted mono-num">${esc((res.elapsed_ms / 1000).toFixed(1))}s</span>` : ''}
        ${renderScopeSummaryHtml(res.active_scope)}
    `;
}

function updateStreamingMarkdownDom(selector, text) {
    if (!rootEl) return;
    const el = rootEl.querySelector(selector);
    if (!el) return;
    const display = text ? text : trCop('waitingAi');
    el.innerHTML = PBWorkbench.renderSafeMarkdown(display);
}

function updateStreamingTurnMarkdownDom(turnId, text) {
    if (!rootEl || !turnId) return;
    const nodes = rootEl.querySelectorAll('[data-turn-md-id]');
    let target = null;
    for (const node of nodes) {
        if (node.getAttribute('data-turn-md-id') === turnId) {
            target = node;
            break;
        }
    }
    if (!target) {
        updateStreamingMarkdownDom('#pcopQaMarkdownBody', text);
        return;
    }
    const display = text ? text : trCop('waitingAi');
    target.innerHTML = PBWorkbench.renderSafeMarkdown(display);
}

function renderEvidenceTurnControlHtml(assistantTurns, selectedTurn) {
    if (!Array.isArray(assistantTurns) || assistantTurns.length === 0) return '';
    if (assistantTurns.length === 1) {
        return `<span class="status-tag muted pcop-evidence-turn-badge mono-num">${esc(trCop('evidenceTurnLabel', { n: 1 }))}</span>`;
    }
    return `
        <select id="pcopEvidenceTurnSelect" class="pcop-evidence-turn-select" aria-label="${esc(trCop('evidenceTurnSelectAria'))}">
            ${assistantTurns.map(({ turn, turnNumber }) => {
                const isSel = selectedTurn && turn.id === selectedTurn.id;
                return `<option value="${esc(turn.id)}"${isSel ? ' selected' : ''}>${esc(trCop('evidenceTurnLabel', { n: turnNumber }))}</option>`;
            }).join('')}
        </select>
    `;
}

function renderEvidenceTabsHtml(counts, activeTab = 'all') {
    if (!counts || (counts.totalCount === 0 && counts.crossCount === 0)) return '';
    const tab = (activeTab === 'docs' || activeTab === 'code') ? activeTab : 'all';
    const allCount = counts.docCount + counts.codeCount;
    return `
        <div class="pcop-evidence-tabs" role="group" aria-label="${esc(trCop('evidenceTabsAria'))}">
            <button type="button" class="pcop-evidence-tab${tab === 'all' ? ' is-active' : ''}" data-pcop-action="evidence-tab" data-evidence-tab="all" aria-pressed="${tab === 'all' ? 'true' : 'false'}">
                <span>${esc(trCop('evidenceTabAll'))}</span>
                <span class="pcop-evidence-tab-count mono-num">(${allCount})</span>
            </button>
            <button type="button" class="pcop-evidence-tab${tab === 'docs' ? ' is-active' : ''}" data-pcop-action="evidence-tab" data-evidence-tab="docs" aria-pressed="${tab === 'docs' ? 'true' : 'false'}">
                <span>${esc(trCop('evidenceTabDocs'))}</span>
                <span class="pcop-evidence-tab-count mono-num">(${counts.docCount})</span>
            </button>
            <button type="button" class="pcop-evidence-tab${tab === 'code' ? ' is-active' : ''}" data-pcop-action="evidence-tab" data-evidence-tab="code" aria-pressed="${tab === 'code' ? 'true' : 'false'}">
                <span>${esc(trCop('evidenceTabCode'))}</span>
                <span class="pcop-evidence-tab-count mono-num">(${counts.codeCount})</span>
            </button>
        </div>
    `;
}

function renderQaEvidenceBodyHtml(turn) {
    if (!turn) {
        const pinnedCount = Array.isArray(state.pinnedDocs) ? state.pinnedDocs.length : 0;
        const ctx = PBWorkbench.getContext();
        const wsCount = Array.isArray(ctx?.selectedDocKeys) ? ctx.selectedDocKeys.length : 0;
        const metaChips = [];
        if (pinnedCount > 0) {
            metaChips.push(`<span class="status-tag info pcop-evidence-empty-chip"><i class="fa-solid fa-thumbtack" aria-hidden="true"></i> ${esc(trCop('evidencePinnedHint', { n: pinnedCount }))}</span>`);
        } else if (wsCount > 0) {
            metaChips.push(`<span class="status-tag muted pcop-evidence-empty-chip"><i class="fa-solid fa-bullseye" aria-hidden="true"></i> ${esc(trCop('evidenceWorkingSetHint', { n: wsCount }))}</span>`);
        }
        return `
            <div class="pcop-evidence-empty">
                <div class="pcop-evidence-empty-icon" aria-hidden="true">
                    <i class="fa-solid fa-book-open"></i>
                </div>
                <div class="pcop-evidence-empty-title">${esc(trCop('evidenceEmptyTitle'))}</div>
                <p class="pcop-evidence-empty-hint">${esc(trCop('evidenceEmptyHint'))}</p>
                ${metaChips.length > 0 ? `<div class="pcop-evidence-empty-meta">${metaChips.join('')}</div>` : ''}
            </div>
        `;
    }

    const refPayload = buildTurnRefPayload(turn);
    const counts = getEvidenceCountsForPayload(turn.citations, refPayload);
    const tab = (state.qa.evidenceTab === 'docs' || state.qa.evidenceTab === 'code') ? state.qa.evidenceTab : 'all';

    if (counts.totalCount === 0 && counts.crossCount === 0) {
        if (turn.streaming) {
            return `
                <div class="pcop-evidence-empty is-loading">
                    <div class="pcop-evidence-empty-icon" aria-hidden="true">
                        <i class="fa-solid fa-spinner fa-spin"></i>
                    </div>
                    <p class="pcop-evidence-empty-hint">${esc(trCop('evidenceLoading'))}</p>
                </div>
            `;
        }
        return `
            <div class="pcop-evidence-empty">
                <div class="pcop-evidence-empty-icon" aria-hidden="true">
                    <i class="fa-regular fa-folder-open"></i>
                </div>
                <p class="pcop-evidence-empty-hint">${esc(trCop('evidenceNoTurnCites'))}</p>
            </div>
        `;
    }

    const verifiedHtml = (tab === 'all' || tab === 'docs')
        ? renderVerifiedSourceDocsHtml(turn.citations, 'qa', turn.id)
        : '';
    const citesHtml = renderCitationsHtml(refPayload, {
        turnId: turn.id,
        isLatest: true,
        filterTab: tab,
        openInEvidencePane: true
    });

    if (!verifiedHtml && !citesHtml) {
        const msgKey = tab === 'docs' ? 'evidenceFilterNoDocs' : (tab === 'code' ? 'evidenceFilterNoCode' : 'evidenceNoTurnCites');
        return `
            <div class="pcop-evidence-empty">
                <p class="pcop-evidence-empty-hint">${esc(trCop(msgKey))}</p>
                ${tab !== 'all' ? `
                    <button type="button" class="btn btn-secondary btn-sm" data-pcop-action="evidence-tab" data-evidence-tab="all">
                        ${esc(trCop('evidenceShowAllBtn'))}
                    </button>
                ` : ''}
            </div>
        `;
    }

    return `${verifiedHtml}${citesHtml}`;
}

function renderDocEvidenceBodyHtml(res, isStreaming = false) {
    if (!res) return '';
    const verifiedHtml = renderVerifiedSourceDocsHtml(res.source_documents, 'doc');
    const hasExtra = (
        (Array.isArray(res.graph_matches) && res.graph_matches.length > 0)
        || (Array.isArray(res.source_symbols) && res.source_symbols.length > 0)
        || (Array.isArray(res.referenced_docs) && res.referenced_docs.length > 0)
        || (Array.isArray(res.source_memories) && res.source_memories.length > 0)
        || (Array.isArray(res.cross_source_relations) && res.cross_source_relations.length > 0)
    );
    const citesHtml = hasExtra
        ? renderCitationsHtml(res, { turnId: 'doc_result', isLatest: true, filterTab: 'all', openInEvidencePane: true })
        : '';
    if (!verifiedHtml && !citesHtml) {
        return `
            <div class="pcop-evidence-empty${isStreaming ? ' is-loading' : ''}">
                <div class="pcop-evidence-empty-icon" aria-hidden="true">
                    <i class="${isStreaming ? 'fa-solid fa-spinner fa-spin' : 'fa-regular fa-folder-open'}"></i>
                </div>
                <p class="pcop-evidence-empty-hint">${esc(isStreaming ? trCop('evidenceLoading') : trCop('evidenceNoTurnCites'))}</p>
            </div>
        `;
    }
    return `${verifiedHtml}${citesHtml}`;
}

function updateEvidencePillDomForTurn(turn, selectedTurnId) {
    if (!rootEl || !turn) return;
    const refPayload = buildTurnRefPayload(turn);
    const counts = getEvidenceCountsForPayload(turn.citations, refPayload);
    const summaryText = formatEvidencePillSummary(counts);
    const isSel = Boolean(selectedTurnId && turn.id === selectedTurnId);

    for (const pill of rootEl.querySelectorAll('.ges-chat-evidence-pill')) {
        if (pill.getAttribute('data-turn-id') !== turn.id) continue;
        pill.classList.toggle('is-active', isSel);
        pill.setAttribute('aria-pressed', isSel ? 'true' : 'false');
        pill.setAttribute('title', isSel ? trCop('evidenceViewing') : trCop('evidencePillInspect'));
        const textNode = pill.querySelector('[data-evidence-pill-text]');
        if (textNode) {
            textNode.textContent = summaryText;
        }
    }
}

function updateShowEvidenceBtnDom(selectedTurn) {
    if (!rootEl) return;
    const btn = rootEl.querySelector('#pcopShowEvidenceBtn');
    if (!btn) return;
    btn.classList.toggle('is-collapsed-only', !state.qa.evidenceCollapsed);
    const labelEl = btn.querySelector('[data-show-evidence-label]');
    if (!labelEl) return;
    const total = selectedTurn
        ? getEvidenceCountsForPayload(selectedTurn.citations, buildTurnRefPayload(selectedTurn)).totalCount
        : 0;
    labelEl.textContent = total > 0
        ? `${trCop('evidenceExpand')} (${total})`
        : trCop('evidenceExpand');
}

function syncQaEvidencePaneDom() {
    if (!rootEl) return false;
    const layoutEl = rootEl.querySelector('.pcop-qa-split-layout');
    const citesEl = rootEl.querySelector('#pcopQaCitationsSlot');
    if (!layoutEl || !citesEl) return false;

    const assistantTurns = getAssistantTurns();
    const selectedTurn = getSelectedEvidenceTurn();
    const selectedId = selectedTurn ? selectedTurn.id : '';
    const refPayload = selectedTurn ? buildTurnRefPayload(selectedTurn) : {};
    const counts = selectedTurn ? getEvidenceCountsForPayload(selectedTurn.citations, refPayload) : null;

    layoutEl.classList.toggle('is-evidence-collapsed', Boolean(state.qa.evidenceCollapsed));

    const turnSlot = rootEl.querySelector('#pcopQaEvidenceTurnSlot');
    if (turnSlot) {
        const existingSel = turnSlot.querySelector('#pcopEvidenceTurnSelect');
        if (existingSel && assistantTurns.length >= 2 && existingSel.options.length === assistantTurns.length) {
            existingSel.value = selectedId;
        } else {
            turnSlot.innerHTML = renderEvidenceTurnControlHtml(assistantTurns, selectedTurn);
        }
    }

    const tabsSlot = rootEl.querySelector('#pcopQaEvidenceTabsSlot');
    if (tabsSlot) {
        tabsSlot.innerHTML = counts ? renderEvidenceTabsHtml(counts, state.qa.evidenceTab) : '';
    }

    citesEl.setAttribute('data-citations-turn-id', selectedId);
    citesEl.innerHTML = renderQaEvidenceBodyHtml(selectedTurn);

    const showSelectionCue = assistantTurns.length >= 2;
    for (const article of rootEl.querySelectorAll('.ges-chat-msg-assistant')) {
        const isSel = showSelectionCue && article.getAttribute('data-turn-id') === selectedId;
        article.classList.toggle('is-evidence-selected', isSel);
    }

    for (const { turn } of assistantTurns) {
        updateEvidencePillDomForTurn(turn, selectedId);
    }

    updateShowEvidenceBtnDom(selectedTurn);
    return true;
}

function updateStreamingMetaDom(tabKey, targetTurnId = '') {
    if (!rootEl) return;
    if (tabKey === 'qa' && state.qa.result) {
        const latestTurn = getLatestAssistantTurn();
        const activeTurn = (targetTurnId ? findQaTurn(targetTurnId) : null)
            || (state.qa.activeStreamTurnId ? findQaTurn(state.qa.activeStreamTurnId) : null)
            || latestTurn;
        const isLatest = Boolean(!activeTurn || (latestTurn && activeTurn.id === latestTurn.id));

        const badgesEl = rootEl.querySelector('#pcopQaAnswerBadges');
        if (badgesEl && isLatest) {
            badgesEl.innerHTML = latestTurn
                ? renderTurnBadgesHtml(latestTurn)
                : renderAnswerBadgesHtml(state.qa.result, { streaming: state.qa.streaming });
        }

        const selectedTurn = getSelectedEvidenceTurn();
        const selectedId = selectedTurn ? selectedTurn.id : '';

        if (activeTurn) {
            updateEvidencePillDomForTurn(activeTurn, selectedId);
        }

        const shouldUpdateLeftPane = Boolean(activeTurn && selectedTurn && activeTurn.id === selectedTurn.id);
        if (shouldUpdateLeftPane) {
            const refPayload = buildTurnRefPayload(activeTurn);
            const counts = getEvidenceCountsForPayload(activeTurn.citations, refPayload);
            const tabsSlot = rootEl.querySelector('#pcopQaEvidenceTabsSlot');
            if (tabsSlot) {
                tabsSlot.innerHTML = renderEvidenceTabsHtml(counts, state.qa.evidenceTab);
            }
            const citesEl = rootEl.querySelector('#pcopQaCitationsSlot');
            if (citesEl) {
                citesEl.setAttribute('data-citations-turn-id', activeTurn.id);
                citesEl.innerHTML = renderQaEvidenceBodyHtml(activeTurn);
            }
            updateShowEvidenceBtnDom(activeTurn);
        }
    } else if (tabKey === 'doc' && state.doc.result) {
        const badgesEl = rootEl.querySelector('#pcopDocAnswerBadges');
        if (badgesEl) {
            badgesEl.innerHTML = renderAnswerBadgesHtml(state.doc.result, {
                streaming: state.doc.streaming,
                docType: state.doc.result.doc_type || state.doc.templateKey
            });
        }
        const docCitesEl = rootEl.querySelector('#pcopDocCitationsSlot');
        if (docCitesEl) {
            docCitesEl.innerHTML = renderDocEvidenceBodyHtml(state.doc.result, state.doc.streaming);
        }
    }
}

function renderTurnBadgesHtml(turn) {
    if (!turn) return '';
    const ref = turn.refData || {};
    const providerLabel = ref.provider_label
        || (turn.providerUsed === 'streaming'
            ? 'Đang kết nối AI...'
            : (turn.providerUsed || ref.provider_used
                ? `${turn.providerUsed || ref.provider_used}${(turn.modelUsed || ref.model_used) ? ` / ${turn.modelUsed || ref.model_used}` : ''}`
                : 'AI'));
    const providerCls = (turn.providerUsed === 'local_rag' || turn.providerUsed === 'streaming') ? 'info' : 'success';
    const rulesCount = Array.isArray(turn.appliedRules) ? turn.appliedRules.length : 0;
    const retrievalMetaTxt = formatRetrievalMetaBadge(ref.retrieval_meta);

    return `
        <span class="status-tag ${providerCls}">
            <i class="fa-solid fa-robot" aria-hidden="true"></i>
            ${esc(providerLabel)}
        </span>
        ${turn.streaming ? `<span class="pcop-stream-pill"><span class="pcop-stream-dot" aria-hidden="true"></span> ${esc(trCop('streamingStatus'))}</span>` : ''}
        ${turn.edited ? `<span class="status-tag warning ges-chat-edited-badge"><i class="fa-solid fa-pen" aria-hidden="true"></i> ${esc(trCop('editedBadge'))}</span>` : ''}
        ${rulesCount > 0 ? `<span class="status-tag info ges-chat-rules-badge"><i class="fa-solid fa-brain" aria-hidden="true"></i> ${esc(trCop('appliedRulesBadge', { count: rulesCount }))}</span>` : ''}
        ${Number(ref.continuations_used || 0) > 0 ? `<span class="status-tag info mono-num">Nối tiếp x${esc(ref.continuations_used)}</span>` : ''}
        ${ref.stopped_by_user ? `<span class="status-tag warning">Đã dừng</span>` : ''}
        ${!turn.streaming && !ref.stopped_by_user && ref.truncated ? `<span class="status-tag warning">Còn dang dở</span>` : ''}
        ${retrievalMetaTxt ? `<span class="status-tag muted mono-num pcop-retrieval-meta-pill"><i class="fa-solid fa-layer-group" aria-hidden="true"></i> ${esc(retrievalMetaTxt)}</span>` : ''}
        ${typeof ref.elapsed_ms === 'number' ? `<span class="status-tag muted mono-num">${esc((ref.elapsed_ms / 1000).toFixed(1))}s</span>` : ''}
        ${renderScopeSummaryHtml(ref.active_scope)}
    `;
}

function renderChatUserTurnHtml(turn) {
    return `
        <article class="ges-chat-msg ges-chat-msg-user" data-turn-id="${esc(turn.id)}">
            <div class="ges-chat-msg-meta">
                <span class="ges-chat-role-label"><i class="fa-regular fa-user" aria-hidden="true"></i> ${esc(trCop('youLabel'))}</span>
            </div>
            <div class="ges-chat-bubble-user">${esc(turn.content).replace(/\n/g, '<br>')}</div>
        </article>
    `;
}

function renderChatAssistantTurnHtml(turn, isLatest, { isSelectedEvidence = false, showSelectionCue = false } = {}) {
    const qa = state.qa;
    const isEditing = qa.editingTurnId === turn.id;
    const isRewriting = qa.rewritingTurnId === turn.id;
    const isBusyRewriting = qa.rewriteBusyTurnId === turn.id;
    const rewriteErr = qa.rewriteError?.[turn.id] || '';
    const versionsCount = Array.isArray(turn.versions) ? turn.versions.length : 1;
    const activeVerIdx = Math.max(0, Math.min(versionsCount - 1, turn.activeVersionIdx || 0));
    const answerText = String(turn.content ?? '');
    const mdDisplay = answerText || (turn.streaming ? trCop('waitingAi') : trCop('emptyAnswer'));
    const canSaveLearning = canSubmitLearning();
    const copyBtnId = isLatest ? ' id="pcopCopyQaAnswerBtn"' : '';
    const copyActionAttr = isLatest ? '' : ` data-pcop-action="copy-turn" data-turn-id="${esc(turn.id)}"`;
    const refPayload = buildTurnRefPayload(turn);
    const counts = getEvidenceCountsForPayload(turn.citations, refPayload);
    const hasEvidence = counts.totalCount > 0 || counts.crossCount > 0;
    const evidenceSummaryText = formatEvidencePillSummary(counts);
    const showEvidencePill = hasEvidence || isLatest || turn.streaming;
    const evidencePillHtml = showEvidencePill
        ? `
            <button type="button" class="ges-chat-evidence-pill${isSelectedEvidence ? ' is-active' : ''}" data-pcop-action="select-evidence-turn" data-turn-id="${esc(turn.id)}" title="${esc(isSelectedEvidence ? trCop('evidenceViewing') : trCop('evidencePillInspect'))}" aria-pressed="${isSelectedEvidence ? 'true' : 'false'}">
                <i class="fa-solid fa-paperclip" aria-hidden="true"></i>
                <span data-evidence-pill-text="${esc(turn.id)}">${esc(evidenceSummaryText)}</span>
            </button>
        `
        : '';

    const bodyHtml = isEditing
        ? `
            <div class="ges-chat-edit-box">
                <textarea class="ges-chat-edit-area" data-edit-turn-id="${esc(turn.id)}" rows="7" aria-label="${esc(trCop('editAnswer'))}">${esc(qa.editingDraft)}</textarea>
                <div class="ges-chat-edit-controls">
                    <button type="button" class="btn btn-primary btn-sm" data-pcop-action="save-edit" data-turn-id="${esc(turn.id)}">
                        <i class="fa-solid fa-check" aria-hidden="true"></i> ${esc(trCop('saveEdit'))}
                    </button>
                    <button type="button" class="btn btn-secondary btn-sm" data-pcop-action="cancel-edit" data-turn-id="${esc(turn.id)}">
                        ${esc(trCop('cancel'))}
                    </button>
                </div>
            </div>
        `
        : `<div${isLatest ? ' id="pcopQaMarkdownBody"' : ''} data-turn-md-id="${esc(turn.id)}" class="markdown-body pcop-markdown-body${turn.streaming ? ' is-streaming' : ''}">${PBWorkbench.renderSafeMarkdown(mdDisplay)}</div>`;

    const savedBadgeHtml = turn.savedToLearning
        ? `
            <div class="ges-chat-saved-row">
                <span class="ges-chat-saved-badge">
                    <i class="fa-solid fa-circle-check" aria-hidden="true"></i>
                    ${esc(trCop('savedToLearning'))}${turn.learningFeedbackId ? ` <code class="code-font">${esc(turn.learningFeedbackId)}</code>` : ''}
                </span>
                <a href="/app/learning" class="ges-chat-learning-link" data-route="/app/learning" data-route-link>
                    <i class="fa-solid fa-arrow-up-right-from-square" aria-hidden="true"></i> ${esc(trCop('viewInLearningHub'))}
                </a>
            </div>
        `
        : '';

    const versionPagerHtml = versionsCount > 1
        ? `
            <div class="ges-chat-version-pager" role="group" aria-label="${esc(trCop('version'))}">
                <button type="button" class="ges-chat-pager-btn" data-pcop-action="prev-version" data-turn-id="${esc(turn.id)}" aria-label="${esc(trCop('prevVersionAria'))}" ${activeVerIdx <= 0 || turn.streaming ? 'disabled' : ''}>
                    <i class="fa-solid fa-chevron-left" aria-hidden="true"></i>
                </button>
                <span class="ges-chat-pager-label mono-num">${activeVerIdx + 1} / ${versionsCount}</span>
                <button type="button" class="ges-chat-pager-btn" data-pcop-action="next-version" data-turn-id="${esc(turn.id)}" aria-label="${esc(trCop('nextVersionAria'))}" ${activeVerIdx >= versionsCount - 1 || turn.streaming ? 'disabled' : ''}>
                    <i class="fa-solid fa-chevron-right" aria-hidden="true"></i>
                </button>
            </div>
        `
        : '';

    const actionsHtml = !turn.streaming && !isEditing
        ? `
            <div class="ges-chat-actions">
                ${evidencePillHtml}
                ${versionPagerHtml}
                <button type="button" class="btn btn-secondary btn-sm"${copyBtnId}${copyActionAttr}>
                    <i class="fa-regular fa-copy" aria-hidden="true"></i> ${esc(trCop('copyMarkdown'))}
                </button>
                <button type="button" class="btn btn-secondary btn-sm" data-pcop-action="edit-turn" data-turn-id="${esc(turn.id)}" ${qa.loading ? 'disabled' : ''}>
                    <i class="fa-solid fa-pen-to-square" aria-hidden="true"></i> ${esc(trCop('editAnswer'))}
                </button>
                <button type="button" class="btn btn-secondary btn-sm${isRewriting ? ' is-active' : ''}" data-pcop-action="toggle-rewrite" data-turn-id="${esc(turn.id)}" ${qa.loading && !isBusyRewriting ? 'disabled' : ''}>
                    <i class="fa-solid fa-wand-sparkles" aria-hidden="true"></i> ${esc(trCop('rewriteWithAi'))}
                </button>
                ${canSaveLearning ? `
                    <button type="button" class="btn btn-secondary btn-sm ges-chat-learn-btn" data-pcop-action="open-save-learning" data-turn-id="${esc(turn.id)}" ${!answerText.trim() ? 'disabled' : ''}>
                        <i class="fa-solid fa-graduation-cap" aria-hidden="true"></i> ${esc(trCop('saveToLearning'))}
                    </button>
                ` : ''}
            </div>
        `
        : (isLatest ? `
            <div class="ges-chat-actions">
                ${evidencePillHtml}
                <button type="button" class="btn btn-secondary btn-sm" id="pcopCopyQaAnswerBtn" disabled>
                    <i class="fa-regular fa-copy" aria-hidden="true"></i> ${esc(trCop('copyMarkdown'))}
                </button>
            </div>
        ` : '');

    const rewriteBarHtml = isRewriting
        ? `
            <div class="ges-chat-rewrite-bar" data-rewrite-bar-turn-id="${esc(turn.id)}">
                <div class="ges-chat-rewrite-chips">
                    ${REWRITE_QUICK_CHIPS.map((chip) => {
                        const chipLabel = trCop(chip.labelKey);
                        return `<button type="button" class="ges-chat-rewrite-chip" data-pcop-action="rewrite-chip" data-turn-id="${esc(turn.id)}" data-chip-text="${esc(chipLabel)}">${esc(chipLabel)}</button>`;
                    }).join('')}
                </div>
                <div class="ges-chat-rewrite-row">
                    <input type="text" class="ges-chat-rewrite-input" data-rewrite-turn-id="${esc(turn.id)}" value="${esc(qa.rewriteInput)}" placeholder="${esc(trCop('rewritePlaceholder'))}" ${isBusyRewriting ? 'disabled' : ''}>
                    <button type="button" class="btn btn-primary btn-sm" data-pcop-action="submit-rewrite" data-turn-id="${esc(turn.id)}" ${qa.loading || isBusyRewriting ? 'disabled' : ''}>
                        <i class="fa-solid ${isBusyRewriting ? 'fa-spinner fa-spin' : 'fa-rotate'}" aria-hidden="true"></i>
                        ${esc(isBusyRewriting ? trCop('rewriteGenerating') : trCop('rewriteSubmit'))}
                    </button>
                </div>
                ${rewriteErr ? `<div class="status-tag danger ges-chat-rewrite-error">${esc(rewriteErr)}</div>` : ''}
            </div>
        `
        : '';

    return `
        <article class="ges-chat-msg ges-chat-msg-assistant${(showSelectionCue && isSelectedEvidence) ? ' is-evidence-selected' : ''}" data-turn-id="${esc(turn.id)}">
            <div class="pcop-answer-head ges-chat-assistant-head">
                <div class="pcop-answer-badges"${isLatest ? ' id="pcopQaAnswerBadges"' : ''}>
                    ${renderTurnBadgesHtml(turn)}
                </div>
            </div>
            ${turn.refData?.fallback_reason ? `
                <div class="ai-fallback-banner" role="status" style="margin-bottom:0.65rem;">
                    <i class="fa-solid fa-circle-info" aria-hidden="true"></i>
                    <span>Chuyển dự phòng sang Local RAG: ${esc(turn.refData.fallback_reason)}</span>
                </div>
            ` : ''}
            ${bodyHtml}
            ${savedBadgeHtml}
            ${actionsHtml}
            ${rewriteBarHtml}
            ${isLatest ? '<div id="pcopQaFeedbackMount"></div>' : ''}
        </article>
    `;
}

function renderRetrievalControlsHtml(qa) {
    const cfg = clampRetrievalSettings(qa);
    const isPresetStd = cfg.limit === 20 && cfg.minScore === 0.20 && cfg.maxContextTokens === 24000;
    const isPresetLarge = cfg.limit === 80 && cfg.minScore === 0.15 && cfg.maxContextTokens === 48000;
    const isPresetDeep = cfg.limit === 200 && cfg.minScore === 0.10 && cfg.maxContextTokens === 64000;
    const minScoreLabel = cfg.minScore > 0 ? cfg.minScore.toFixed(2) : `0.00 (${trCop('retrievalAuto')})`;
    return `
        <div class="pcop-retrieval-wrap">
            <button type="button" id="pcopRetrievalToggleBtn" class="pcop-retrieval-toggle${qa.retrievalPopoverOpen ? ' is-open' : ''}" data-pcop-action="toggle-retrieval-popover" aria-expanded="${qa.retrievalPopoverOpen ? 'true' : 'false'}" aria-controls="pcopRetrievalPopover" ${qa.loading ? 'disabled' : ''}>
                <i class="fa-solid fa-sliders" aria-hidden="true"></i>
                <span class="pcop-retrieval-toggle-label">${esc(trCop('retrievalToggle'))}</span>
                <span id="pcopRetrievalSummaryChip" class="pcop-retrieval-summary mono-num">${esc(formatRetrievalSummary(cfg))}</span>
            </button>
            <div id="pcopRetrievalPopover" class="pcop-retrieval-popover" role="dialog" aria-label="${esc(trCop('retrievalTitle'))}"${qa.retrievalPopoverOpen ? '' : ' hidden'}>
                <div class="pcop-retrieval-popover-head">
                    <span class="pcop-retrieval-popover-title">
                        <i class="fa-solid fa-sliders" aria-hidden="true"></i>
                        ${esc(trCop('retrievalTitle'))}
                    </span>
                    <button type="button" class="pcop-retrieval-icon-btn" data-pcop-action="close-retrieval-popover" aria-label="${esc(trCop('retrievalCloseAria'))}">
                        <i class="fa-solid fa-xmark" aria-hidden="true"></i>
                    </button>
                </div>
                <div class="pcop-retrieval-presets" role="group" aria-label="Retrieval presets">
                    <button type="button" class="pcop-retrieval-preset-btn${isPresetStd ? ' is-active' : ''}" data-pcop-action="retrieval-preset" data-preset="std">${esc(trCop('retrievalPresetStd'))}</button>
                    <button type="button" class="pcop-retrieval-preset-btn${isPresetLarge ? ' is-active' : ''}" data-pcop-action="retrieval-preset" data-preset="large">${esc(trCop('retrievalPresetLarge'))}</button>
                    <button type="button" class="pcop-retrieval-preset-btn${isPresetDeep ? ' is-active' : ''}" data-pcop-action="retrieval-preset" data-preset="deep">${esc(trCop('retrievalPresetDeep'))}</button>
                </div>
                <div class="pcop-retrieval-field">
                    <div class="pcop-retrieval-field-head">
                        <label for="pcopRetrievalLimitNum">${esc(trCop('retrievalLimitLabel'))}</label>
                        <input type="number" id="pcopRetrievalLimitNum" class="pcop-retrieval-num mono-num" min="5" max="300" step="1" value="${cfg.limit}" inputmode="numeric">
                    </div>
                    <input type="range" id="pcopRetrievalLimitRange" class="pcop-retrieval-range" min="5" max="300" step="5" value="${cfg.limit}">
                </div>
                <div class="pcop-retrieval-field">
                    <div class="pcop-retrieval-field-head">
                        <label for="pcopRetrievalMinScoreRange">${esc(trCop('retrievalMinScoreLabel'))}</label>
                        <span id="pcopRetrievalMinScoreVal" class="pcop-retrieval-val mono-num">${esc(minScoreLabel)}</span>
                    </div>
                    <input type="range" id="pcopRetrievalMinScoreRange" class="pcop-retrieval-range" min="0" max="0.80" step="0.05" value="${cfg.minScore.toFixed(2)}">
                </div>
                <div class="pcop-retrieval-grid-2">
                    <div class="pcop-retrieval-field">
                        <label for="pcopRetrievalBudget">${esc(trCop('retrievalBudgetLabel'))}</label>
                        <select id="pcopRetrievalBudget" class="pcop-retrieval-select">
                            ${RETRIEVAL_BUDGET_OPTIONS.map((tok) => `<option value="${tok}"${cfg.maxContextTokens === tok ? ' selected' : ''}>${formatTokenShort(tok)} tokens</option>`).join('')}
                        </select>
                    </div>
                    <div class="pcop-retrieval-field">
                        <label for="pcopRetrievalChunks">${esc(trCop('retrievalChunksPerDocLabel'))}</label>
                        <select id="pcopRetrievalChunks" class="pcop-retrieval-select">
                            ${RETRIEVAL_CHUNKS_OPTIONS.map((val) => `<option value="${val}"${cfg.maxChunksPerDoc === val ? ' selected' : ''}>${esc(val === 0 ? trCop('retrievalAuto') : String(val))}</option>`).join('')}
                        </select>
                    </div>
                </div>
                <div class="pcop-retrieval-popover-foot">
                    <button type="button" class="btn btn-secondary btn-sm" data-pcop-action="retrieval-reset">
                        <i class="fa-solid fa-rotate-left" aria-hidden="true"></i> ${esc(trCop('retrievalReset'))}
                    </button>
                    <button type="button" class="btn btn-primary btn-sm" data-pcop-action="close-retrieval-popover">
                        ${esc(trCop('retrievalDone'))}
                    </button>
                </div>
            </div>
        </div>
    `;
}

function renderTab1QaHtml() {
    const qa = state.qa;
    const thread = Array.isArray(qa.thread) ? qa.thread : [];
    const hasThread = thread.length > 0;
    const pairCount = getQaPairCount();
    const assistantTurns = getAssistantTurns();
    const latestAssistant = getLatestAssistantTurn();
    const latestCompleted = getLatestCompletedAssistantTurn();
    const selectedEvidenceTurn = getSelectedEvidenceTurn();
    const selectedEvidenceId = selectedEvidenceTurn ? selectedEvidenceTurn.id : '';
    const selectedEvidenceCounts = selectedEvidenceTurn
        ? getEvidenceCountsForPayload(selectedEvidenceTurn.citations, buildTurnRefPayload(selectedEvidenceTurn))
        : null;
    const showEvidenceCount = selectedEvidenceCounts ? selectedEvidenceCounts.totalCount : 0;
    const showEvidenceLabel = showEvidenceCount > 0
        ? `${trCop('evidenceExpand')} (${showEvidenceCount})`
        : trCop('evidenceExpand');
    const showSelectionCue = assistantTurns.length >= 2;
    const showQuickFinalize = thread.length >= 2 && Boolean(latestCompleted) && canSubmitLearning();

    const evidencePaneHtml = `
        <aside id="pcopQaEvidencePane" class="pcop-evidence-pane card" aria-label="${esc(trCop('evidencePaneTitle'))}">
            <div class="pcop-evidence-header">
                <div class="pcop-evidence-title">
                    <i class="fa-solid fa-book-open" aria-hidden="true"></i>
                    <span>${esc(trCop('evidencePaneTitle'))}</span>
                </div>
                <div class="pcop-evidence-header-controls">
                    <div id="pcopQaEvidenceTurnSlot" class="pcop-evidence-turn-slot">
                        ${renderEvidenceTurnControlHtml(assistantTurns, selectedEvidenceTurn)}
                    </div>
                    <button type="button" class="btn btn-secondary btn-sm pcop-evidence-collapse-btn" data-pcop-action="toggle-evidence-pane" title="${esc(trCop('evidenceCollapse'))}" aria-label="${esc(trCop('evidenceCollapse'))}">
                        <i class="fa-solid fa-angles-left" aria-hidden="true"></i>
                    </button>
                </div>
            </div>
            <div id="pcopQaEvidenceTabsSlot">
                ${selectedEvidenceCounts ? renderEvidenceTabsHtml(selectedEvidenceCounts, qa.evidenceTab) : ''}
            </div>
            <div id="pcopQaCitationsSlot" class="pcop-evidence-body"${selectedEvidenceId ? ` data-citations-turn-id="${esc(selectedEvidenceId)}"` : ''}>
                ${renderQaEvidenceBodyHtml(selectedEvidenceTurn)}
            </div>
        </aside>
    `;

    const showEvidenceBtnHtml = `
        <button type="button" id="pcopShowEvidenceBtn" class="btn btn-secondary btn-sm pcop-evidence-expand-btn${qa.evidenceCollapsed ? '' : ' is-collapsed-only'}" data-pcop-action="toggle-evidence-pane" title="${esc(trCop('evidenceExpand'))}">
            <i class="fa-solid fa-book-open" aria-hidden="true"></i>
            <span data-show-evidence-label>${esc(showEvidenceLabel)}</span>
        </button>
    `;

    const threadHeaderHtml = hasThread
        ? `
            <div class="ges-chat-thread-header">
                <div class="ges-chat-thread-title">
                    <i class="fa-solid fa-comments" aria-hidden="true"></i>
                    <span>${esc(trCop('threadHeading'))} · ${esc(trCop('threadTurnCount', { count: Math.max(1, pairCount) }))}</span>
                </div>
                <div class="ges-chat-thread-header-actions">
                    ${showEvidenceBtnHtml}
                    ${showQuickFinalize ? `
                        <button type="button" class="btn btn-primary btn-sm" data-pcop-action="open-save-learning-latest">
                            <i class="fa-solid fa-graduation-cap" aria-hidden="true"></i> ${esc(trCop('finalizeToLearning'))}
                        </button>
                    ` : ''}
                    <button type="button" class="btn btn-secondary btn-sm" data-pcop-action="new-thread">
                        <i class="fa-solid fa-plus" aria-hidden="true"></i> ${esc(trCop('newConversation'))}
                    </button>
                </div>
            </div>
        `
        : '';

    const threadBodyHtml = hasThread
        ? `
            <div class="ges-chat-thread-card card">
                ${threadHeaderHtml}
                <div id="pcopChatThread" class="ges-chat-thread" role="log" aria-live="polite" aria-label="${esc(trCop('threadHeading'))}">
                    ${thread.map((turn) => {
                        if (turn.role === 'user') return renderChatUserTurnHtml(turn);
                        return renderChatAssistantTurnHtml(
                            turn,
                            Boolean(latestAssistant && turn.id === latestAssistant.id),
                            {
                                isSelectedEvidence: Boolean(selectedEvidenceId && turn.id === selectedEvidenceId),
                                showSelectionCue
                            }
                        );
                    }).join('')}
                </div>
            </div>
        `
        : '';

    const emptyRestoreRowHtml = !hasThread && qa.evidenceCollapsed
        ? `<div class="pcop-chat-restore-row">${showEvidenceBtnHtml}</div>`
        : '';

    return `
        <div class="pcop-qa-split-layout${qa.evidenceCollapsed ? ' is-evidence-collapsed' : ''}">
            ${evidencePaneHtml}
            <section id="pcopQaChatPane" class="pcop-chat-pane" aria-label="${esc(trCop('threadHeading'))}">
                ${emptyRestoreRowHtml}
                ${threadBodyHtml}

                <div class="card pcop-panel-card pcop-ask-card ges-chat-composer-card">
                    ${!hasThread && !qa.loading ? `
                        <div class="ges-starter-chips pcop-starter-chips" role="group" aria-label="${esc(trCop('starterAria'))}">
                            ${STARTER_PROMPTS.map((starter, idx) => `
                                <button type="button" class="pcop-prompt-chip ges-starter-chip" data-starter-prompt-idx="${idx}">
                                    <i class="fa-solid fa-wand-magic-sparkles" aria-hidden="true"></i> ${esc(trCop(starter.labelKey))}
                                </button>
                            `).join('')}
                        </div>
                    ` : ''}

                    <div class="form-group pcop-ask-field">
                        <label for="pcopQaPrompt">${esc(trCop('chatPlaceholderTitle'))}</label>
                        <textarea id="pcopQaPrompt" rows="3" placeholder="${esc(trCop('qaPlaceholder'))}">${esc(qa.prompt)}</textarea>
                    </div>

                    <div class="pcop-controls-row">
                        <div class="pcop-checkboxes">
                            <div class="pcop-source-depth-group">
                                <label class="pcop-check-label">
                                    <input type="checkbox" id="pcopQaIncludeSource" ${qa.includeSourceCode ? 'checked' : ''}>
                                    <span>${esc(trCop('includeSourceLabel'))}</span>
                                </label>
                                <label class="pcop-code-depth-wrap${!qa.includeSourceCode ? ' is-disabled' : ''}" for="pcopQaCodeDepth">
                                    <span class="pcop-code-depth-label">${esc(trCop('codeDepthLabel'))}</span>
                                    <select id="pcopQaCodeDepth" class="pcop-code-depth-select" aria-label="${esc(trCop('codeDepthLabel'))}" ${(!qa.includeSourceCode || qa.loading) ? 'disabled' : ''}>
                                        <option value="12" ${Number(qa.graphLimit) === 12 ? 'selected' : ''}>${esc(trCop('codeDepthCompact'))}</option>
                                        <option value="24" ${Number(qa.graphLimit) === 24 ? 'selected' : ''}>${esc(trCop('codeDepthBalanced'))}</option>
                                        <option value="40" ${Number(qa.graphLimit) === 40 ? 'selected' : ''}>${esc(trCop('codeDepthDeep'))}</option>
                                    </select>
                                </label>
                            </div>
                            <label class="pcop-check-label">
                                <input type="checkbox" id="pcopQaUseWs" ${qa.useWorkingSet ? 'checked' : ''}>
                                <span>${esc(trCop('useWsLabel'))}</span>
                            </label>
                            <label class="pcop-check-label" title="Hiển thị câu trả lời từng chữ ngay khi AI đang xử lý, giúp giảm thời gian chờ đợi.">
                                <input type="checkbox" id="pcopQaStream" ${qa.useStreaming ? 'checked' : ''} ${qa.loading ? 'disabled' : ''}>
                                <span>${esc(trCop('streamLabel'))}</span>
                            </label>
                            ${renderRetrievalControlsHtml(qa)}
                        </div>
                        <div class="pcop-action-btns">
                            ${qa.streaming ? `
                                <button type="button" id="pcopQaStopBtn" class="btn btn-secondary pcop-stop-btn" title="Dừng tạo phản hồi ngay để giải phóng tài nguyên AI">
                                    <i class="fa-solid fa-stop" aria-hidden="true"></i> ${esc(trCop('stopGenerating'))}
                                </button>
                            ` : ''}
                            <button type="button" id="pcopQaClearBtn" class="btn btn-secondary" ${(!hasThread && !qa.prompt.trim() && !qa.error) ? 'disabled' : ''}>
                                <i class="fa-solid fa-eraser" aria-hidden="true"></i> ${esc(trCop('clearConversation'))}
                            </button>
                            <button type="button" id="pcopQaSubmitBtn" class="btn btn-primary" ${qa.loading ? 'disabled' : ''}>
                                <i class="fa-solid ${qa.loading ? 'fa-spinner fa-spin' : 'fa-paper-plane'}" aria-hidden="true"></i>
                                ${esc(qa.streaming ? trCop('sendingLabel') : (qa.loading ? trCop('analyzingLabel') : trCop('send')))}
                            </button>
                        </div>
                    </div>

                    ${qa.error ? `<div class="status-tag danger" style="margin-top:0.65rem;">${esc(qa.error)}</div>` : ''}
                </div>
            </section>
        </div>
    `;
}

function renderDocTemplateOptionsHtml(selectedTemplateId, selectedTemplateKey) {
    const projectUploaded = state.projectTemplates.filter(
        t => !t.is_builtin || (t.project_id && t.project_id !== '__global__')
    );
    const globalBuiltins = state.projectTemplates.filter(
        t => t.is_builtin && (!t.project_id || t.project_id === '__global__')
    );
    const activeVal = selectedTemplateId ? `tpl:${selectedTemplateId}` : selectedTemplateKey;

    if (projectUploaded.length === 0 && globalBuiltins.length === 0) {
        return PM_DOC_TEMPLATES.map(
            t => `<option value="${esc(t.value)}"${selectedTemplateKey === t.value ? ' selected' : ''}>${esc(t.label)}</option>`
        ).join('');
    }

    const apiTemplateKeys = new Set(
        state.projectTemplates
            .map(t => String(t?.template_key || '').trim().toLowerCase())
            .filter(Boolean)
    );
    const dedupedFallback = PM_DOC_TEMPLATES.filter(
        t => !apiTemplateKeys.has(String(t.value || '').trim().toLowerCase())
    );

    const parts = [];
    if (projectUploaded.length > 0) {
        parts.push(`<optgroup label="Template dự án (Đã tải lên)">${projectUploaded.map(t => {
            const val = `tpl:${t.id}`;
            return `<option value="${esc(val)}"${activeVal === val ? ' selected' : ''}>${esc(formatTemplateOptionLabel(t))}</option>`;
        }).join('')}</optgroup>`);
    }
    if (globalBuiltins.length > 0) {
        parts.push(`<optgroup label="Template hệ thống (Template Hub)">${globalBuiltins.map(t => {
            const val = `tpl:${t.id}`;
            return `<option value="${esc(val)}"${activeVal === val ? ' selected' : ''}>${esc(formatTemplateOptionLabel(t))}</option>`;
        }).join('')}</optgroup>`);
    }
    if (dedupedFallback.length > 0) {
        parts.push(`<optgroup label="Mẫu Copilot tiêu chuẩn">${dedupedFallback.map(
            t => `<option value="${esc(t.value)}"${activeVal === t.value ? ' selected' : ''}>${esc(t.label)}</option>`
        ).join('')}</optgroup>`);
    }
    return parts.join('');
}

function renderTab2DocHtml() {
    const d = state.doc;
    const res = d.result;
    const savedDoc = res?.saved_doc || null;
    const savedDocKey = savedDoc?.doc_key || savedDoc?.document?.doc_key || '';
    const savedDocVer = savedDoc?.version || savedDoc?.version_label || '';
    const docText = res ? String(res.document ?? res.results ?? '') : '';
    const mdDisplay = docText || (d.streaming ? '_Đang chờ phản hồi từ mô hình AI..._' : '');
    const appliedTpl = res?.template_applied && typeof res.template_applied === 'object' ? res.template_applied : null;
    const resolvedExportTplId = String(d.templateId || appliedTpl?.id || findProjectTemplateByKey(d.templateKey)?.id || '').trim();
    const resolvedExportTpl = findProjectTemplateById(resolvedExportTplId) || appliedTpl;
    const exportFmtBadge = resolvedExportTpl?.format_type ? ` ${formatTemplateFormatBadge(resolvedExportTpl.format_type)}` : '';

    return `
        <div class="card pcop-panel-card">
            <div class="pcop-grid-2">
                <div class="form-group">
                    <label for="pcopDocTemplate">
                        Mẫu tài liệu PM / BA (v3.1.0 Suite)
                        <a href="/app/templates" data-route="/app/templates" data-route-link style="margin-left:0.5rem;font-size:0.74rem;font-weight:500;">Quản lý Template</a>
                    </label>
                    <select id="pcopDocTemplate">
                        ${renderDocTemplateOptionsHtml(d.templateId, d.templateKey)}
                    </select>
                </div>
                <div class="pcop-checkboxes" style="align-self:end;padding-bottom:0.35rem;">
                    <label class="pcop-check-label">
                        <input type="checkbox" id="pcopDocIncludeSource" ${d.includeSourceCode ? 'checked' : ''}>
                        <span>Kèm ngữ cảnh Source Code</span>
                    </label>
                    <label class="pcop-check-label">
                        <input type="checkbox" id="pcopDocUseWs" ${d.useWorkingSet ? 'checked' : ''}>
                        <span>Chỉ dùng phạm vi tài liệu</span>
                    </label>
                    <label class="pcop-check-label" title="Hiển thị nội dung từng chữ ngay khi AI đang soạn thảo, giúp giảm thời gian chờ đợi trên AI nội bộ.">
                        <input type="checkbox" id="pcopDocStream" ${d.useStreaming ? 'checked' : ''} ${d.loading ? 'disabled' : ''}>
                        <span>Hiển thị dần từng chữ (Streaming)</span>
                    </label>
                </div>
            </div>

            <div class="form-group" style="margin-top:0.65rem;">
                <label for="pcopDocPrompt">Mô tả phạm vi &amp; hướng dẫn soạn thảo (<kbd class="kbd-chip">⌘/Ctrl + Enter</kbd>)</label>
                <textarea id="pcopDocPrompt" rows="3" placeholder="VD: Soạn SRS cho tính năng đối soát thanh toán tự động dựa trên tài liệu đã ghim và API backend hiện tại...">${esc(d.prompt)}</textarea>
            </div>

            <div class="pcop-save-doc-box">
                <label class="pcop-check-label" style="font-weight:600;">
                    <input type="checkbox" id="pcopDocSaveAs" ${d.saveAsDoc ? 'checked' : ''}>
                    <span><i class="fa-solid fa-cloud-arrow-up" aria-hidden="true"></i> Lưu trực tiếp thành phiên bản mới trong Document Hub</span>
                </label>
                ${d.saveAsDoc ? `
                    <div class="pcop-grid-2" style="margin-top:0.65rem;">
                        <div class="form-group">
                            <label for="pcopDocSaveKey">Document Key (doc_key)</label>
                            <input type="text" id="pcopDocSaveKey" class="code-font" value="${esc(d.docKey)}" placeholder="VD: payment_reconciliation_srs (để trống sẽ tự sinh)">
                        </div>
                        <div class="form-group">
                            <label for="pcopDocSaveTitle">Tiêu đề tài liệu (Title)</label>
                            <input type="text" id="pcopDocSaveTitle" value="${esc(d.title)}" placeholder="VD: Đặc tả Đối soát Thanh toán">
                        </div>
                        <div class="form-group">
                            <label for="pcopDocSaveFolder">Thư mục (folder_path)</label>
                            <input type="text" id="pcopDocSaveFolder" class="code-font" value="${esc(d.folderPath)}" placeholder="/specs/payments">
                        </div>
                        <div class="form-group">
                            <label for="pcopDocSaveSummary">Ghi chú phiên bản (change_summary)</label>
                            <input type="text" id="pcopDocSaveSummary" value="${esc(d.changeSummary)}" placeholder="VD: Khởi tạo v1 từ Workspace Copilot">
                        </div>
                    </div>
                ` : ''}
            </div>

            <div class="pcop-controls-row" style="margin-top:0.75rem;">
                <span class="description-text" style="margin:0;font-size:0.8rem;">
                    Tự động kế thừa tài liệu đã ghim, phiên bản cụ thể và quy tắc M8 đã duyệt.
                </span>
                <div class="pcop-action-btns">
                    ${(d.streaming || d.loading) ? `
                        <button type="button" id="pcopDocStopBtn" class="btn btn-secondary pcop-stop-btn" title="Dừng soạn thảo ngay để giải phóng tài nguyên AI">
                            <i class="fa-solid fa-stop" aria-hidden="true"></i> Dừng tạo
                        </button>
                    ` : ''}
                    <button type="button" id="pcopDocGenerateBtn" class="btn btn-primary" ${d.loading ? 'disabled' : ''}>
                        <i class="fa-solid ${d.loading ? 'fa-spinner fa-spin' : 'fa-file-pen'}" aria-hidden="true"></i>
                        ${d.streaming ? 'Đang soạn dần...' : (d.loading ? 'Đang soạn tài liệu...' : 'Tạo Tài liệu PM / BA')}
                    </button>
                </div>
            </div>

            ${d.error ? `<div class="status-tag danger" style="margin-top:0.65rem;">${esc(d.error)}</div>` : ''}
        </div>

        ${res ? `
            <div class="pcop-doc-result-split">
                <aside class="pcop-evidence-pane card" aria-label="${esc(trCop('docEvidencePaneTitle'))}">
                    <div class="pcop-evidence-header">
                        <div class="pcop-evidence-title">
                            <i class="fa-solid fa-book-open" aria-hidden="true"></i>
                            <span>${esc(trCop('docEvidencePaneTitle'))}</span>
                        </div>
                    </div>
                    <div id="pcopDocCitationsSlot" class="pcop-evidence-body">
                        ${renderDocEvidenceBodyHtml(res, d.streaming)}
                    </div>
                </aside>
                <div class="pcop-doc-output-pane">
                    <div class="card pcop-answer-card">
                        <div class="pcop-answer-head">
                            <div class="pcop-answer-badges" id="pcopDocAnswerBadges">
                                ${renderAnswerBadgesHtml(res, { streaming: d.streaming, docType: res.doc_type || d.templateKey })}
                            </div>
                            <div style="display:flex;gap:0.45rem;flex-wrap:wrap;">
                                ${(!d.streaming && !d.loading && String(res.document || '').trim() && (res.stopped_by_user || res.truncated || d.error)) ? `
                                    <button type="button" class="btn btn-primary btn-sm" id="pcopContinueDocBtn" title="Tiếp tục sinh nối tiếp từ phần đã có">
                                        <i class="fa-solid fa-forward-step" aria-hidden="true"></i> Tiếp tục nối tiếp
                                    </button>
                                ` : ''}
                                <button type="button" class="btn btn-secondary btn-sm" id="pcopCopyDocMdBtn">
                                    <i class="fa-regular fa-copy" aria-hidden="true"></i> Sao chép Markdown
                                </button>
                                <button type="button" class="btn btn-secondary btn-sm" id="pcopExportDocViaTemplateBtn" ${(!resolvedExportTplId || d.streaming || d.exportingTemplate || !docText.trim()) ? 'disabled' : ''} title="${esc(resolvedExportTplId ? 'Xuất tài liệu theo định dạng gốc của Template' : 'Chọn một Template từ Template Hub để xuất theo định dạng gốc')}">
                                    <i class="fa-solid ${d.exportingTemplate ? 'fa-spinner fa-spin' : 'fa-file-export'}" aria-hidden="true"></i>
                                    ${d.exportingTemplate ? 'Đang xuất...' : `Export via Template${esc(exportFmtBadge)}`}
                                </button>
                                ${savedDocKey ? `
                                    <a href="/app/docs?doc_key=${encodeURIComponent(savedDocKey)}" class="btn btn-primary btn-sm" data-route="/app/docs?doc_key=${encodeURIComponent(savedDocKey)}" data-route-link>
                                        <i class="fa-solid fa-arrow-up-right-from-square" aria-hidden="true"></i> Mở trong Document Hub
                                    </a>
                                ` : ''}
                            </div>
                        </div>
                        ${res.fallback_reason ? `
                            <div class="ai-fallback-banner" role="status" style="margin-bottom:0.75rem;">
                                <i class="fa-solid fa-circle-info" aria-hidden="true"></i>
                                <span>Chuyển dự phòng sang Local RAG: ${esc(res.fallback_reason)}</span>
                            </div>
                        ` : ''}
                        ${savedDoc ? `
                            <div class="pcop-saved-banner">
                                <i class="fa-solid fa-circle-check" aria-hidden="true"></i>
                                <span>Đã lưu thành công vào Document Hub: <code class="code-font">${esc(savedDocKey || 'document')}</code>${savedDocVer ? ` · phiên bản <strong>${esc(savedDocVer)}</strong>` : ''}.</span>
                            </div>
                        ` : ''}
                        <div id="pcopDocMarkdownBody" class="markdown-body pcop-markdown-body${d.streaming ? ' is-streaming' : ''}">${PBWorkbench.renderSafeMarkdown(mdDisplay)}</div>
                        <div id="pcopDocFeedbackMount"></div>
                    </div>
                </div>
            </div>
        ` : ''}
    `;
}

function renderTab3QcHtml() {
    const qc = state.qc;
    const isDiff = qc.mode === 'doc_diff';

    // Combine project docs + pinned docs for dropdown
    const docOptionsMap = new Map();
    state.pinnedDocs.forEach(p => docOptionsMap.set(p.docKey, { doc_key: p.docKey, title: p.title }));
    state.projectDocs.forEach(d => {
        if (!docOptionsMap.has(d.doc_key)) docOptionsMap.set(d.doc_key, d);
    });
    if (qc.docKey && !docOptionsMap.has(qc.docKey)) {
        docOptionsMap.set(qc.docKey, { doc_key: qc.docKey, title: qc.docKey });
    }
    const docOptionsList = Array.from(docOptionsMap.values());
    const versionsForSelected = state.docVersionsCache.get(qc.docKey) || [];

    const selectedCount = qc.selectedIndices.size;
    const totalCount = qc.testcases.length;
    const qcTemplates = getQcFilteredTemplates();
    const defaultSetAuthor = qc.saveSetAuthor || getCurrentActorName();
    const defaultSetTitle = qc.saveSetTitle || (qc.docKey ? `Testcases - ${qc.docKey}` : `AI Testcases - ${state.projectId}`);

    return `
        <div class="card pcop-panel-card">
            <div class="pcop-mode-pills" role="radiogroup" aria-label="Nguồn sinh testcase">
                <button type="button" class="pcop-mode-pill ${!isDiff ? 'active' : ''}" data-qc-mode="doc_and_source" aria-pressed="${!isDiff}">
                    <i class="fa-solid fa-file-code" aria-hidden="true"></i> Từ Tài liệu / Version đang chọn + Source Code
                </button>
                <button type="button" class="pcop-mode-pill ${isDiff ? 'active' : ''}" data-qc-mode="doc_diff" aria-pressed="${isDiff}">
                    <i class="fa-solid fa-code-compare" aria-hidden="true"></i> Từ Diff giữa 2 phiên bản tài liệu
                </button>
            </div>

            ${!isDiff ? `
                <div class="pcop-grid-3" style="margin-top:0.75rem;">
                    <div class="form-group">
                        <label for="pcopQcDocSelect">Tài liệu mục tiêu (doc_key)</label>
                        <select id="pcopQcDocSelect">
                            <option value="">— Dùng tài liệu đã ghim / Phạm vi tài liệu —</option>
                            ${docOptionsList.map(d => `<option value="${esc(d.doc_key)}"${qc.docKey === d.doc_key ? ' selected' : ''}>${esc(d.title)} (${esc(d.doc_key)})</option>`).join('')}
                        </select>
                    </div>
                    <div class="form-group">
                        <label for="pcopQcDocVersion">Phiên bản tài liệu (version)</label>
                        <input type="text" id="pcopQcDocVersion" list="pcopQcVersionsDatalist" class="code-font" value="${esc(qc.docVersion)}" placeholder="VD: v1.1.0 hoặc latest">
                        <datalist id="pcopQcVersionsDatalist">
                            ${versionsForSelected.map(v => `<option value="${esc(v)}"></option>`).join('')}
                        </datalist>
                    </div>
                    <div class="form-group">
                        <label for="pcopQcMaxCases">Số lượng testcase tối đa</label>
                        <input type="number" id="pcopQcMaxCases" min="1" max="100" value="${esc(qc.maxCases)}">
                    </div>
                </div>
                <div class="form-group" style="margin-top:0.6rem;">
                    <label for="pcopQcPrompt">Yêu cầu trọng tâm cho QC (tùy chọn)</label>
                    <textarea id="pcopQcPrompt" rows="2" placeholder="VD: Tập trung vào biên giá trị (boundary), lỗi phân quyền RBAC và xử lý timeout thanh toán...">${esc(qc.prompt)}</textarea>
                </div>
            ` : `
                <div class="pcop-grid-4" style="margin-top:0.75rem;">
                    <div class="form-group">
                        <label for="pcopQcDocSelect">Tài liệu cần so sánh (doc_key)</label>
                        <select id="pcopQcDocSelect">
                            <option value="">— Chọn tài liệu —</option>
                            ${docOptionsList.map(d => `<option value="${esc(d.doc_key)}"${qc.docKey === d.doc_key ? ' selected' : ''}>${esc(d.title)} (${esc(d.doc_key)})</option>`).join('')}
                        </select>
                    </div>
                    <div class="form-group">
                        <label for="pcopQcFromVer">Từ phiên bản (from_version)</label>
                        <input type="text" id="pcopQcFromVer" list="pcopQcVersionsDatalist" class="code-font" value="${esc(qc.fromVersion)}" placeholder="VD: v1.0.0">
                    </div>
                    <div class="form-group">
                        <label for="pcopQcToVer">Đến phiên bản (to_version)</label>
                        <input type="text" id="pcopQcToVer" list="pcopQcVersionsDatalist" class="code-font" value="${esc(qc.toVersion)}" placeholder="VD: v1.1.0">
                    </div>
                    <div class="form-group">
                        <label for="pcopQcMaxCases">Số testcase tối đa</label>
                        <input type="number" id="pcopQcMaxCases" min="1" max="100" value="${esc(qc.maxCases)}">
                    </div>
                    <datalist id="pcopQcVersionsDatalist">
                        ${versionsForSelected.map(v => `<option value="${esc(v)}"></option>`).join('')}
                    </datalist>
                </div>
            `}

            <div class="form-group" style="margin-top:0.65rem;">
                <label for="pcopQcTemplateSelect">
                    QC Template (tùy chọn — áp dụng cấu trúc khi sinh &amp; xuất Excel)
                    <a href="/app/templates" data-route="/app/templates" data-route-link style="margin-left:0.5rem;font-size:0.74rem;font-weight:500;">Quản lý Template</a>
                </label>
                <select id="pcopQcTemplateSelect">
                    <option value="">— Tự động / Mặc định (không ép template) —</option>
                    ${qcTemplates.map(tpl => `<option value="${esc(tpl.id)}"${String(qc.templateId) === String(tpl.id) ? ' selected' : ''}>${esc(formatTemplateOptionLabel(tpl))}</option>`).join('')}
                </select>
            </div>

            <div class="pcop-controls-row" style="margin-top:0.75rem;">
                <div class="pcop-checkboxes">
                    <label class="pcop-check-label">
                        <input type="checkbox" id="pcopQcIncludeSource" ${qc.includeSourceCode ? 'checked' : ''}>
                        <span>Kèm ngữ cảnh Source Code</span>
                    </label>
                    <label class="pcop-check-label">
                        <input type="checkbox" id="pcopQcUseWs" ${qc.useWorkingSet ? 'checked' : ''}>
                        <span>Chỉ dùng phạm vi tài liệu</span>
                    </label>
                    <label class="pcop-check-label" title="Hiển thị tiến trình và nội dung sinh test case trực tiếp theo từng bước">
                        <input type="checkbox" id="pcopQcStream" ${qc.useStreaming ? 'checked' : ''} ${qc.loading ? 'disabled' : ''}>
                        <span>Hiện tiến trình / stream trực tiếp</span>
                    </label>
                </div>
                <div class="pcop-action-btns">
                    ${(qc.streaming || qc.loading) ? `
                        <button type="button" id="pcopQcStopBtn" class="btn btn-secondary pcop-stop-btn" title="Dừng sinh test case ngay để giải phóng tài nguyên AI">
                            <i class="fa-solid fa-stop" aria-hidden="true"></i> Dừng sinh
                        </button>
                    ` : ''}
                    <button type="button" id="pcopQcGenerateBtn" class="btn btn-primary" ${qc.loading ? 'disabled' : ''}>
                        <i class="fa-solid ${qc.loading ? 'fa-spinner fa-spin' : 'fa-flask-vial'}" aria-hidden="true"></i>
                        ${qc.streaming ? 'Đang stream Testcase...' : (qc.loading ? 'Đang sinh Testcase...' : 'Sinh Testcase cho QC')}
                    </button>
                </div>
            </div>

            ${qc.error ? `<div class="status-tag danger" style="margin-top:0.65rem;">${esc(qc.error)}</div>` : ''}
        </div>

        ${(qc.streaming || (qc.stoppedByUser && (qc.streamText || qc.streamPhase))) ? `
            <div class="card pcop-qc-stream-preview${qc.stoppedByUser && !qc.streaming ? ' is-stopped' : ''}" id="pcopQcStreamPreview" role="status" aria-live="polite">
                ${renderQcStreamPreviewInnerHtml(qc)}
            </div>
        ` : ''}

        ${totalCount > 0 ? `
            <div class="card pcop-qc-results-card">
                <div class="pcop-qc-toolbar">
                    <div class="pcop-qc-select-group">
                        <button type="button" class="btn btn-secondary btn-sm" id="pcopQcSelectAllBtn">Chọn tất cả</button>
                        <button type="button" class="btn btn-secondary btn-sm" id="pcopQcDeselectAllBtn">Bỏ chọn</button>
                        <span class="status-tag info mono-num">Đã chọn: ${selectedCount} / ${totalCount}</span>
                        ${renderTemplateAppliedBadgeHtml(qc.result?.template_applied)}
                    </div>
                    <div class="pcop-qc-export-group">
                        <select id="pcopQcCycleSelect" aria-label="Chọn UAT Cycle" style="min-width:190px;">
                            <option value="">— Chọn UAT Cycle —</option>
                            ${qc.uatCycles.map(c => `<option value="${esc(c.id)}"${String(qc.selectedCycleId) === String(c.id) ? ' selected' : ''}>${esc(c.name || c.title || c.cycle_code || c.id)} (${esc(c.status || 'planned')})</option>`).join('')}
                        </select>
                        <button type="button" class="btn btn-secondary btn-sm" id="pcopQcToggleQuickCycleBtn">
                            <i class="fa-solid fa-plus" aria-hidden="true"></i> Tạo Cycle nhanh
                        </button>
                        <button type="button" class="btn btn-primary btn-sm" id="pcopQcPushUatBtn" ${qc.pushingUat || selectedCount === 0 ? 'disabled' : ''}>
                            <i class="fa-solid ${qc.pushingUat ? 'fa-spinner fa-spin' : 'fa-upload'}" aria-hidden="true"></i>
                            <span id="pcopPushProgressLabel">${qc.pushingUat ? `Đang đẩy ${esc(qc.pushProgressText)}...` : 'Đẩy vào UAT Cycle'}</span>
                        </button>
                        <button type="button" class="btn btn-secondary btn-sm" id="pcopQcToggleSaveSetBtn" ${qc.savingMemberSet ? 'disabled' : ''}>
                            <i class="fa-solid ${qc.savingMemberSet ? 'fa-spinner fa-spin' : 'fa-users-rectangle'}" aria-hidden="true"></i> Save as Member Set
                        </button>
                        <button type="button" class="btn btn-secondary btn-sm" id="pcopQcOpenCompareBtn" title="Mở trang so sánh Test Case giữa nhiều thành viên">
                            <i class="fa-solid fa-code-compare" aria-hidden="true"></i> So sánh Member Sets
                        </button>
                        <button type="button" class="btn btn-secondary btn-sm" id="pcopQcExportXlsxBtn" ${qc.exportingXlsx ? 'disabled' : ''}>
                            <i class="fa-solid ${qc.exportingXlsx ? 'fa-spinner fa-spin' : 'fa-file-excel'}" aria-hidden="true"></i> Tải Excel (.xlsx)
                        </button>
                        <button type="button" class="btn btn-secondary btn-sm" id="pcopQcCopyMdBtn">
                            <i class="fa-regular fa-copy" aria-hidden="true"></i> Copy Markdown / Gherkin
                        </button>
                    </div>
                </div>

                ${qc.saveSetOpen ? `
                    <div class="pcop-quick-cycle-form" id="pcopQcSaveSetForm">
                        <input type="text" id="pcopQcSaveSetAuthor" value="${esc(defaultSetAuthor)}" placeholder="Thành viên thực hiện (author_member)" aria-label="Thành viên thực hiện">
                        <input type="text" id="pcopQcSaveSetTitle" value="${esc(defaultSetTitle)}" placeholder="Tên bộ Test Case (VD: AI Testcases - Login)" aria-label="Tên bộ Test Case">
                        <button type="button" class="btn btn-primary btn-sm" id="pcopQcSaveSetSubmitBtn" ${qc.savingMemberSet ? 'disabled' : ''}>
                            ${qc.savingMemberSet ? 'Đang lưu...' : 'Lưu Member Set'}
                        </button>
                        <button type="button" class="btn btn-secondary btn-sm" id="pcopQcSaveSetCancelBtn">Hủy</button>
                    </div>
                ` : ''}

                ${qc.lastSavedSetId ? `
                    <div class="pcop-saved-banner" style="margin-bottom:0.65rem;">
                        <i class="fa-solid fa-circle-check" aria-hidden="true"></i>
                        <span>Đã lưu Member Set (<code class="code-font">${esc(qc.lastSavedSetId)}</code>). Mở <a href="/app/qa/compare" data-route="/app/qa/compare" data-route-link>So sánh Test Case</a> để đối chiếu với các thành viên khác.</span>
                    </div>
                ` : ''}

                ${qc.quickCycleOpen ? `
                    <div class="pcop-quick-cycle-form">
                        <input type="text" id="pcopQuickCycleName" value="${esc(qc.quickCycleName)}" placeholder="Tên UAT Cycle (vd: Sprint 18 Payment Regression)">
                        <input type="text" id="pcopQuickCycleTag" class="code-font" value="${esc(qc.quickCycleTag)}" placeholder="Release tag (vd: v3.1.0-rc1)">
                        <button type="button" class="btn btn-primary btn-sm" id="pcopQuickCycleSubmitBtn" ${qc.quickCycleSaving ? 'disabled' : ''}>
                            ${qc.quickCycleSaving ? 'Đang tạo...' : 'Lưu Cycle'}
                        </button>
                        <button type="button" class="btn btn-secondary btn-sm" id="pcopQuickCycleCancelBtn">Hủy</button>
                    </div>
                ` : ''}

                <div class="pcop-tc-table-wrap">
                    <table class="pcop-tc-table">
                        <thead>
                            <tr>
                                <th style="width:36px;"><input type="checkbox" id="pcopQcMasterCb" ${selectedCount === totalCount && totalCount > 0 ? 'checked' : ''} aria-label="Chọn tất cả testcase"></th>
                                <th style="width:120px;">Mã / Phân loại</th>
                                <th>Tiêu đề &amp; Các bước thực hiện</th>
                                <th>Kết quả mong đợi</th>
                                <th style="width:160px;">Tham chiếu</th>
                            </tr>
                        </thead>
                        <tbody>
                            ${qc.testcases.map((tc, idx) => {
                                const checked = qc.selectedIndices.has(idx);
                                return `
                                    <tr class="${checked ? 'is-selected' : ''}">
                                        <td>
                                            <input type="checkbox" class="pcop-tc-cb" data-tc-idx="${idx}" ${checked ? 'checked' : ''} aria-label="Chọn ${esc(tc.id)}">
                                        </td>
                                        <td>
                                            <div class="code-font" style="font-weight:700;font-size:0.78rem;">${esc(tc.id)}</div>
                                            <div style="display:flex;gap:0.25rem;flex-wrap:wrap;margin-top:0.3rem;">
                                                <span class="status-tag ${priorityPillClass(tc.priority)}">${esc(tc.priority)}</span>
                                                <span class="status-tag ${severityPillClass(tc.severity)}">${esc(tc.severity)}</span>
                                            </div>
                                            <div style="margin-top:0.25rem;">
                                                <span class="status-tag muted">${esc(tc.category)}</span>
                                            </div>
                                        </td>
                                        <td>
                                            <div style="font-weight:600;color:var(--text-primary);margin-bottom:0.3rem;">${esc(tc.title)}</div>
                                            ${tc.preconditions.length ? `<div class="pcop-tc-pre"><strong>Điều kiện:</strong> ${esc(tc.preconditions.join('; '))}</div>` : ''}
                                            ${tc.steps.length ? `<ol class="pcop-tc-steps">${tc.steps.map(st => `<li>${esc(st)}</li>`).join('')}</ol>` : '<span class="description-text" style="font-size:0.78rem;">—</span>'}
                                        </td>
                                        <td style="font-size:0.82rem;line-height:1.45;">${esc(tc.expected_result)}</td>
                                        <td class="code-font" style="font-size:0.74rem;color:var(--text-muted);word-break:break-word;">${esc(tc.doc_source_ref)}</td>
                                    </tr>
                                `;
                            }).join('')}
                        </tbody>
                    </table>
                </div>

                <div style="display:flex;align-items:center;justify-content:space-between;gap:0.75rem;flex-wrap:wrap;margin-top:0.65rem;">
                    <span class="description-text" style="margin:0;font-size:0.78rem;">
                        Sau khi đẩy, xem tiến độ thực thi tại <a href="/app/qa/uat" data-route="/app/qa/uat" data-route-link>UAT Cycles</a> hoặc đối chiếu nhiều thành viên tại <a href="/app/qa/compare" data-route="/app/qa/compare" data-route-link>So sánh Test Case</a>.
                    </span>
                </div>
                <div id="pcopQcFeedbackMount"></div>
            </div>
        ` : ''}
    `;
}

// =========================================================================
// Main Render & Event Binding
// =========================================================================

function render() {
    if (!rootEl) return;
    injectCopilotStyles();

    if (PBWorkbench.isPortalOnly()) {
        rootEl.innerHTML = `<div class="card"><div class="status-tag warning">Workspace Copilot chỉ dành cho thành viên nội bộ.</div></div>`;
        return;
    }

    const activeBody = state.activeTab === 'qa'
        ? renderTab1QaHtml()
        : state.activeTab === 'doc'
            ? renderTab2DocHtml()
            : renderTab3QcHtml();

    const hasSearchFilter = Boolean(
        state.search.sourceFilter ||
        (state.search.branchFilter && state.search.branchFilter !== getSafeBranch(state.branch))
    );

    rootEl.innerHTML = `
        <div class="pcop-shell">
            <!-- Top Unified Context & Quick Search Strip -->
            <div class="pcop-header-card card">
                <div class="pcop-header-top">
                    <div>
                        <h2 class="pcop-title">
                            <i class="fa-solid fa-wand-magic-sparkles" aria-hidden="true" style="color:var(--brand);"></i>
                            Trợ lý Dự án
                        </h2>
                        <p class="pcop-header-subtitle">
                            Hỏi đáp tài liệu, nghiệp vụ và mã nguồn dự án; soạn tài liệu hoặc testcase.
                        </p>
                    </div>
                    <div class="pcop-top-pills" id="pcopTopPillsSlot">
                        ${renderAiPillHtml()}
                        ${renderSilentRagPillHtml()}
                        ${renderWorkingSetPillHtml()}
                        ${renderAiSettingsLinkHtml()}
                    </div>
                </div>

                <form id="pcopUnifiedSearchForm" class="pcop-search-bar">
                    <input type="search" id="pcopSearchInput" class="pcop-search-input-main" value="${esc(state.search.query)}" placeholder="Tìm tài liệu, phiên bản hoặc mã nguồn dự án...">
                    <button type="button" id="pcopToggleSearchFiltersBtn" class="btn btn-secondary btn-sm pcop-filter-toggle-btn${hasSearchFilter ? ' has-active-filter' : ''}" aria-expanded="${state.search.filtersOpen ? 'true' : 'false'}" title="Mở rộng bộ lọc Source / Branch">
                        <i class="fa-solid fa-sliders" aria-hidden="true"></i>
                        <span>Source / Branch${hasSearchFilter ? ' •' : ''}</span>
                    </button>
                    <button type="submit" id="pcopSearchSubmitBtn" class="btn btn-primary btn-sm" ${state.search.loading ? 'disabled' : ''}>
                        <i class="fa-solid ${state.search.loading ? 'fa-spinner fa-spin' : 'fa-magnifying-glass'}" aria-hidden="true"></i> Tìm
                    </button>
                    ${state.search.filtersOpen ? `
                        <div class="pcop-search-filters-row">
                            <select id="pcopSearchSource" aria-label="Lọc theo Source">
                                <option value="">Tất cả Source</option>
                                <option value="__shared__"${state.search.sourceFilter === '__shared__' ? ' selected' : ''}>Tài liệu dùng chung (__shared__)</option>
                                ${state.sourcesList.map(src => `<option value="${esc(src.source_id)}"${state.search.sourceFilter === src.source_id ? ' selected' : ''}>${esc(src.name)} (${esc(src.source_id)})</option>`).join('')}
                            </select>
                            <select id="pcopSearchBranch" class="code-font" aria-label="Chọn Branch">
                                ${state.branchOptions.map(br => `<option value="${esc(br)}"${state.search.branchFilter === br ? ' selected' : ''}>${esc(br)}</option>`).join('')}
                            </select>
                        </div>
                    ` : ''}
                </form>

                ${renderSearchTrayHtml()}
                ${renderPinnedChipsBarHtml()}
            </div>

            <!-- 3 Focused Sub-Tabs -->
            <div class="pcop-subnav" role="tablist" aria-label="Chức năng Workspace Copilot">
                <button type="button" role="tab" class="pcop-subnav-btn ${state.activeTab === 'qa' ? 'active' : ''}" aria-selected="${state.activeTab === 'qa'}" data-pcop-tab="qa">
                    <i class="fa-solid fa-comments" aria-hidden="true"></i> ${esc(trCop('tabQa'))}
                </button>
                <button type="button" role="tab" class="pcop-subnav-btn ${state.activeTab === 'doc' ? 'active' : ''}" aria-selected="${state.activeTab === 'doc'}" data-pcop-tab="doc">
                    <i class="fa-solid fa-file-pen" aria-hidden="true"></i> ${esc(trCop('tabDoc'))}
                </button>
                <button type="button" role="tab" class="pcop-subnav-btn ${state.activeTab === 'qc' ? 'active' : ''}" aria-selected="${state.activeTab === 'qc'}" data-pcop-tab="qc">
                    <i class="fa-solid fa-flask-vial" aria-hidden="true"></i> ${esc(trCop('tabQc'))}
                </button>
            </div>

            <div class="pcop-tab-body">
                ${activeBody}
            </div>
        </div>
    `;

    bindEvents();
}

function syncRetrievalUiDom() {
    if (!rootEl) return;
    const cfg = clampRetrievalSettings(state.qa);
    state.qa.limit = cfg.limit;
    state.qa.minScore = cfg.minScore;
    state.qa.maxContextTokens = cfg.maxContextTokens;
    state.qa.maxChunksPerDoc = cfg.maxChunksPerDoc;
    saveRetrievalSettings(state.qa);

    const summaryEl = rootEl.querySelector('#pcopRetrievalSummaryChip');
    if (summaryEl) summaryEl.textContent = formatRetrievalSummary(cfg);
    const numEl = rootEl.querySelector('#pcopRetrievalLimitNum');
    if (numEl && document.activeElement !== numEl) numEl.value = String(cfg.limit);
    const rangeEl = rootEl.querySelector('#pcopRetrievalLimitRange');
    if (rangeEl) rangeEl.value = String(cfg.limit);
    const scoreRange = rootEl.querySelector('#pcopRetrievalMinScoreRange');
    if (scoreRange) scoreRange.value = cfg.minScore.toFixed(2);
    const scoreVal = rootEl.querySelector('#pcopRetrievalMinScoreVal');
    if (scoreVal) scoreVal.textContent = cfg.minScore > 0 ? cfg.minScore.toFixed(2) : `0.00 (${trCop('retrievalAuto')})`;
    const budgetSel = rootEl.querySelector('#pcopRetrievalBudget');
    if (budgetSel) budgetSel.value = String(cfg.maxContextTokens);
    const chunksSel = rootEl.querySelector('#pcopRetrievalChunks');
    if (chunksSel) chunksSel.value = String(cfg.maxChunksPerDoc);

    const isStd = cfg.limit === 20 && cfg.minScore === 0.20 && cfg.maxContextTokens === 24000;
    const isLarge = cfg.limit === 80 && cfg.minScore === 0.15 && cfg.maxContextTokens === 48000;
    const isDeep = cfg.limit === 200 && cfg.minScore === 0.10 && cfg.maxContextTokens === 64000;
    rootEl.querySelectorAll('[data-pcop-action="retrieval-preset"]').forEach((pBtn) => {
        const key = pBtn.getAttribute('data-preset');
        const active = (key === 'std' && isStd) || (key === 'large' && isLarge) || (key === 'deep' && isDeep);
        pBtn.classList.toggle('is-active', active);
    });
}

function setRetrievalPopoverOpen(isOpen) {
    state.qa.retrievalPopoverOpen = Boolean(isOpen);
    const pop = rootEl?.querySelector('#pcopRetrievalPopover');
    const tog = rootEl?.querySelector('#pcopRetrievalToggleBtn');
    if (pop) pop.hidden = !state.qa.retrievalPopoverOpen;
    if (tog) {
        tog.classList.toggle('is-open', state.qa.retrievalPopoverOpen);
        tog.setAttribute('aria-expanded', state.qa.retrievalPopoverOpen ? 'true' : 'false');
    }
}

async function handleChatActionClick(event) {
    const btn = event.target && event.target.closest ? event.target.closest('[data-pcop-action]') : null;
    if (!btn || !rootEl || !rootEl.contains(btn)) return;
    const action = btn.getAttribute('data-pcop-action');
    const turnId = btn.getAttribute('data-turn-id') || '';

    if (action === 'toggle-retrieval-popover') {
        event.preventDefault();
        setRetrievalPopoverOpen(!state.qa.retrievalPopoverOpen);
        return;
    }
    if (action === 'close-retrieval-popover') {
        event.preventDefault();
        setRetrievalPopoverOpen(false);
        return;
    }
    if (action === 'retrieval-preset') {
        event.preventDefault();
        const preset = btn.getAttribute('data-preset');
        const map = {
            std: { limit: 20, minScore: 0.20, maxContextTokens: 24000, maxChunksPerDoc: 0 },
            large: { limit: 80, minScore: 0.15, maxContextTokens: 48000, maxChunksPerDoc: 0 },
            deep: { limit: 200, minScore: 0.10, maxContextTokens: 64000, maxChunksPerDoc: 0 }
        };
        if (map[preset]) {
            Object.assign(state.qa, map[preset]);
            syncRetrievalUiDom();
        }
        return;
    }
    if (action === 'retrieval-reset') {
        event.preventDefault();
        Object.assign(state.qa, RETRIEVAL_DEFAULTS);
        syncRetrievalUiDom();
        return;
    }

    if (action === 'new-thread') {
        event.preventDefault();
        clearQaConversation();
        return;
    }
    if (action === 'open-save-learning-latest') {
        event.preventDefault();
        const latest = getLatestCompletedAssistantTurn();
        if (latest) openSaveLearningDialog(latest.id);
        return;
    }
    if (action === 'open-save-learning') {
        event.preventDefault();
        openSaveLearningDialog(turnId);
        return;
    }
    if (action === 'copy-turn') {
        event.preventDefault();
        const turn = findQaTurn(turnId);
        if (!turn) return;
        const ok = await copyText(String(turn.content || ''));
        PBWorkbench.showToast(trCop(ok ? 'copySuccess' : 'copyFail'), ok ? 'success' : 'error', ok ? 2200 : 4000);
        return;
    }
    if (action === 'edit-turn') {
        event.preventDefault();
        const turn = findQaTurn(turnId);
        if (!turn || turn.role !== 'assistant' || turn.streaming) return;
        state.qa.editingTurnId = turn.id;
        state.qa.editingDraft = String(turn.content || '');
        state.qa.rewritingTurnId = null;
        render();
        requestAnimationFrame(() => {
            const ta = rootEl?.querySelector('.ges-chat-edit-area');
            if (ta) {
                ta.focus();
                ta.setSelectionRange(ta.value.length, ta.value.length);
            }
        });
        return;
    }
    if (action === 'cancel-edit') {
        event.preventDefault();
        state.qa.editingTurnId = null;
        state.qa.editingDraft = '';
        render();
        return;
    }
    if (action === 'save-edit') {
        event.preventDefault();
        const turn = findQaTurn(turnId);
        if (!turn || turn.role !== 'assistant') return;
        const ta = Array.from(rootEl?.querySelectorAll('.ges-chat-edit-area') || [])
            .find((el) => el.getAttribute('data-edit-turn-id') === turn.id);
        const nextText = String(ta ? ta.value : state.qa.editingDraft).trim();
        if (!nextText) {
            PBWorkbench.showToast(trCop('editEmptyWarn'), 'warning');
            return;
        }
        if (nextText !== String(turn.content || '')) {
            turn.versions.push(nextText);
            turn.activeVersionIdx = turn.versions.length - 1;
        }
        turn.content = nextText;
        turn.edited = true;
        state.qa.editingTurnId = null;
        state.qa.editingDraft = '';
        syncLegacyQaResultFromThread();
        saveQaThreadToStorage();
        render();
        PBWorkbench.showToast(trCop('editSavedToast'), 'success', 3200);
        return;
    }
    if (action === 'toggle-rewrite') {
        event.preventDefault();
        const turn = findQaTurn(turnId);
        if (!turn || turn.role !== 'assistant' || turn.streaming) return;
        if (state.qa.rewritingTurnId === turn.id) {
            state.qa.rewritingTurnId = null;
            state.qa.rewriteInput = '';
        } else {
            state.qa.rewritingTurnId = turn.id;
            state.qa.rewriteInput = '';
            state.qa.editingTurnId = null;
            state.qa.rewriteError = { ...state.qa.rewriteError, [turn.id]: '' };
        }
        render();
        if (state.qa.rewritingTurnId === turn.id) {
            requestAnimationFrame(() => {
                const inp = Array.from(rootEl?.querySelectorAll('.ges-chat-rewrite-input') || [])
                    .find((el) => el.getAttribute('data-rewrite-turn-id') === turn.id);
                if (inp) inp.focus();
            });
        }
        return;
    }
    if (action === 'rewrite-chip') {
        event.preventDefault();
        const chipText = btn.getAttribute('data-chip-text') || '';
        if (!chipText) return;
        state.qa.rewritingTurnId = turnId;
        state.qa.rewriteInput = chipText;
        const inp = Array.from(rootEl?.querySelectorAll('.ges-chat-rewrite-input') || [])
            .find((el) => el.getAttribute('data-rewrite-turn-id') === turnId);
        if (inp) {
            inp.value = chipText;
            inp.focus();
        }
        return;
    }
    if (action === 'submit-rewrite') {
        event.preventDefault();
        await runTurnRewrite(turnId);
        return;
    }
    if (action === 'select-evidence-turn') {
        event.preventDefault();
        if (!turnId || !findQaTurn(turnId)) return;
        state.qa.selectedEvidenceTurnId = turnId;
        state.qa.evidenceCollapsed = false;
        if (!syncQaEvidencePaneDom()) {
            render();
        }
        if (typeof window !== 'undefined' && window.matchMedia && window.matchMedia('(max-width: 1079px)').matches) {
            rootEl.querySelector('#pcopQaEvidencePane')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
        }
        return;
    }
    if (action === 'toggle-evidence-pane') {
        event.preventDefault();
        const isCompact = typeof window !== 'undefined' && window.matchMedia && window.matchMedia('(max-width: 1079px)').matches;
        if (isCompact && btn.id === 'pcopShowEvidenceBtn' && !state.qa.evidenceCollapsed) {
            rootEl.querySelector('#pcopQaEvidencePane')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
            return;
        }
        state.qa.evidenceCollapsed = !state.qa.evidenceCollapsed;
        if (!syncQaEvidencePaneDom()) {
            render();
        }
        return;
    }
    if (action === 'evidence-tab') {
        event.preventDefault();
        const nextTab = String(btn.getAttribute('data-evidence-tab') || 'all').trim();
        state.qa.evidenceTab = (nextTab === 'docs' || nextTab === 'code') ? nextTab : 'all';
        if (!syncQaEvidencePaneDom()) {
            render();
        }
        return;
    }
    if (action === 'code-repo-filter') {
        event.preventDefault();
        if (!turnId) return;
        const repoId = String(btn.getAttribute('data-repo-id') || '').trim();
        const nextFilters = { ...(state.qa.codeRepoFilter || {}) };
        if (repoId) {
            nextFilters[turnId] = repoId;
        } else {
            delete nextFilters[turnId];
        }
        state.qa.codeRepoFilter = nextFilters;
        if (!updateTurnCodeSymbolsPanelDom(turnId)) {
            render();
        }
        return;
    }
    if (action === 'toggle-code-expand') {
        event.preventDefault();
        if (!turnId) return;
        const nextExpanded = { ...(state.qa.expandedCodeTurns || {}) };
        if (nextExpanded[turnId]) {
            delete nextExpanded[turnId];
        } else {
            nextExpanded[turnId] = true;
        }
        state.qa.expandedCodeTurns = nextExpanded;
        if (!updateTurnCodeSymbolsPanelDom(turnId)) {
            render();
        }
        return;
    }
    if (action === 'prev-version' || action === 'next-version') {
        event.preventDefault();
        const turn = findQaTurn(turnId);
        if (!turn || !Array.isArray(turn.versions) || turn.versions.length <= 1 || turn.streaming) return;
        const delta = action === 'prev-version' ? -1 : 1;
        const nextIdx = Math.max(0, Math.min(turn.versions.length - 1, (turn.activeVersionIdx || 0) + delta));
        if (nextIdx === turn.activeVersionIdx) return;
        turn.activeVersionIdx = nextIdx;
        turn.content = turn.versions[nextIdx];
        syncLegacyQaResultFromThread();
        saveQaThreadToStorage();
        render();
    }
}

function handleChatInput(event) {
    const target = event.target;
    if (!target || !target.matches) return;
    if (target.matches('.ges-chat-edit-area')) {
        state.qa.editingDraft = target.value;
    } else if (target.matches('.ges-chat-rewrite-input')) {
        state.qa.rewriteInput = target.value;
    } else if (target.id === 'pcopRetrievalLimitRange') {
        state.qa.limit = Math.max(5, Math.min(300, Math.round(Number(target.value) || RETRIEVAL_DEFAULTS.limit)));
        const numEl = rootEl?.querySelector('#pcopRetrievalLimitNum');
        if (numEl) numEl.value = String(state.qa.limit);
        syncRetrievalUiDom();
    } else if (target.id === 'pcopRetrievalLimitNum') {
        const val = Number(target.value);
        if (Number.isFinite(val) && val >= 5 && val <= 300) {
            state.qa.limit = Math.round(val);
            syncRetrievalUiDom();
        }
    } else if (target.id === 'pcopRetrievalMinScoreRange') {
        const val = Number(target.value);
        state.qa.minScore = Number.isFinite(val) ? Math.max(0, Math.min(0.80, Math.round(val * 20) / 20)) : RETRIEVAL_DEFAULTS.minScore;
        syncRetrievalUiDom();
    }
}

function handleChatKeydown(event) {
    const target = event.target;
    if (event.key === 'Escape' && state.qa.retrievalPopoverOpen) {
        setRetrievalPopoverOpen(false);
        return;
    }
    if (!target || !target.matches) return;
    if (target.matches('.ges-chat-rewrite-input') && event.key === 'Enter' && !event.shiftKey) {
        event.preventDefault();
        const turnId = target.getAttribute('data-rewrite-turn-id') || '';
        if (turnId) runTurnRewrite(turnId);
    }
}

function handleChatChange(event) {
    const target = event.target;
    if (!target) return;
    if (target.id === 'pcopRetrievalLimitNum') {
        const val = Number(target.value);
        state.qa.limit = Number.isFinite(val) ? Math.max(5, Math.min(300, Math.round(val))) : RETRIEVAL_DEFAULTS.limit;
        target.value = String(state.qa.limit);
        syncRetrievalUiDom();
        return;
    }
    if (target.id === 'pcopRetrievalBudget') {
        const val = Number(target.value);
        state.qa.maxContextTokens = RETRIEVAL_BUDGET_OPTIONS.includes(val) ? val : RETRIEVAL_DEFAULTS.maxContextTokens;
        syncRetrievalUiDom();
        return;
    }
    if (target.id === 'pcopRetrievalChunks') {
        const val = Number(target.value);
        state.qa.maxChunksPerDoc = RETRIEVAL_CHUNKS_OPTIONS.includes(val) ? val : RETRIEVAL_DEFAULTS.maxChunksPerDoc;
        syncRetrievalUiDom();
        return;
    }
    if (target.id !== 'pcopEvidenceTurnSelect') return;
    const turnId = String(target.value || '').trim();
    if (!turnId || !findQaTurn(turnId)) return;
    state.qa.selectedEvidenceTurnId = turnId;
    state.qa.evidenceCollapsed = false;
    if (!syncQaEvidencePaneDom()) {
        render();
    }
}

function bindEvents() {
    if (!rootEl) return;

    if (!citationDelegatedRoots.has(rootEl)) {
        citationDelegatedRoots.add(rootEl);
        rootEl.addEventListener('click', handleCitationActionClick);
    }
    if (!chatDelegatedRoots.has(rootEl)) {
        chatDelegatedRoots.add(rootEl);
        rootEl.addEventListener('click', handleChatActionClick);
        rootEl.addEventListener('input', handleChatInput);
        rootEl.addEventListener('keydown', handleChatKeydown);
        rootEl.addEventListener('change', handleChatChange);
    }

    // Top pills
    rootEl.querySelector('#pcopWorkingSetPill')?.addEventListener('click', openWorkingSetModal);

    // Unified Search bar
    rootEl.querySelector('#pcopToggleSearchFiltersBtn')?.addEventListener('click', () => {
        state.search.filtersOpen = !state.search.filtersOpen;
        render();
    });
    rootEl.querySelector('#pcopSearchSource')?.addEventListener('change', (e) => {
        state.search.sourceFilter = e.target.value;
    });
    rootEl.querySelector('#pcopSearchBranch')?.addEventListener('change', (e) => {
        state.search.branchFilter = e.target.value;
    });
    rootEl.querySelector('#pcopSearchInput')?.addEventListener('input', (e) => {
        state.search.query = e.target.value;
    });
    rootEl.querySelector('#pcopUnifiedSearchForm')?.addEventListener('submit', (e) => {
        e.preventDefault();
        runUnifiedSearch();
    });
    rootEl.querySelector('#pcopCloseTrayBtn')?.addEventListener('click', () => {
        state.search.trayOpen = false;
        render();
    });

    // Search result doc cards
    rootEl.querySelectorAll('[data-doc-ver-idx]').forEach((sel) => {
        sel.addEventListener('change', (e) => {
            const idx = Number(sel.getAttribute('data-doc-ver-idx'));
            if (state.search.docs[idx]) {
                state.search.docs[idx].selected_version = e.target.value;
            }
        });
    });
    rootEl.querySelectorAll('[data-pin-doc-idx]').forEach((btn) => {
        btn.addEventListener('click', () => {
            const idx = Number(btn.getAttribute('data-pin-doc-idx'));
            const doc = state.search.docs[idx];
            if (doc) {
                pinDocument(doc.doc_key, doc.selected_version, doc.title, doc.folder_path);
            }
        });
    });
    rootEl.querySelectorAll('[data-jump-qc-idx]').forEach((btn) => {
        btn.addEventListener('click', async () => {
            const idx = Number(btn.getAttribute('data-jump-qc-idx'));
            const doc = state.search.docs[idx];
            if (!doc) return;
            pinDocument(doc.doc_key, doc.selected_version, doc.title, doc.folder_path);
            state.qc.mode = 'doc_and_source';
            state.qc.docKey = doc.doc_key;
            state.qc.docVersion = doc.selected_version || '';
            state.activeTab = 'qc';
            state.search.trayOpen = false;
            await ensureDocVersionsLoaded(doc.doc_key);
            render();
        });
    });
    rootEl.querySelectorAll('[data-insert-sym-idx]').forEach((btn) => {
        btn.addEventListener('click', () => {
            const idx = Number(btn.getAttribute('data-insert-sym-idx'));
            const sym = state.search.symbols[idx];
            if (!sym) return;
            const snippet = `[Symbol: ${sym.name}${sym.file_path ? ` (${sym.file_path})` : ''}]`;
            if (state.activeTab === 'doc') {
                state.doc.prompt = state.doc.prompt ? `${state.doc.prompt}\n${snippet}` : `Phân tích & tài liệu hóa ${snippet}: `;
            } else if (state.activeTab === 'qc') {
                state.qc.prompt = state.qc.prompt ? `${state.qc.prompt}\n${snippet}` : `Sinh testcase kiểm tra ${snippet}`;
            } else {
                state.qa.prompt = state.qa.prompt ? `${state.qa.prompt}\n${snippet}` : `Phân tích luồng xử lý và ảnh hưởng của ${snippet}`;
            }
            PBWorkbench.showToast(`Đã đưa symbol "${sym.name}" vào câu hỏi.`, 'success', 2200);
            render();
        });
    });

    // Pinned chips bar
    rootEl.querySelectorAll('[data-unpin-key]').forEach((btn) => {
        btn.addEventListener('click', () => {
            unpinDocument(btn.getAttribute('data-unpin-key'));
        });
    });
    rootEl.querySelector('#pcopClearPinsBtn')?.addEventListener('click', clearPinnedDocuments);

    // Sub-tabs
    rootEl.querySelectorAll('[data-pcop-tab]').forEach((btn) => {
        btn.addEventListener('click', () => {
            const next = btn.getAttribute('data-pcop-tab');
            if (!next || next === state.activeTab) return;
            state.activeTab = next;
            render();
        });
    });

    // Tab 1 bindings
    if (state.activeTab === 'qa') {
        rootEl.querySelectorAll('[data-quick-prompt-idx]').forEach((btn) => {
            btn.addEventListener('click', () => {
                const idx = Number(btn.getAttribute('data-quick-prompt-idx'));
                if (QUICK_PROMPTS[idx]) {
                    state.qa.prompt = QUICK_PROMPTS[idx];
                    const ta = rootEl.querySelector('#pcopQaPrompt');
                    if (ta) {
                        ta.value = state.qa.prompt;
                        ta.focus();
                    }
                }
            });
        });
        const qaTa = rootEl.querySelector('#pcopQaPrompt');
        qaTa?.addEventListener('input', (e) => { state.qa.prompt = e.target.value; });
        qaTa?.addEventListener('keydown', (e) => {
            if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
                e.preventDefault();
                runQaAnalysis();
            }
        });
        rootEl.querySelector('#pcopQaIncludeSource')?.addEventListener('change', (e) => {
            state.qa.includeSourceCode = e.target.checked;
            const depthSel = rootEl.querySelector('#pcopQaCodeDepth');
            if (depthSel) depthSel.disabled = !e.target.checked || state.qa.loading;
            const depthWrap = rootEl.querySelector('.pcop-code-depth-wrap');
            if (depthWrap) depthWrap.classList.toggle('is-disabled', !e.target.checked);
        });
        rootEl.querySelector('#pcopQaCodeDepth')?.addEventListener('change', (e) => {
            const val = Number(e.target.value);
            state.qa.graphLimit = [12, 24, 40].includes(val) ? val : 24;
        });
        rootEl.querySelector('#pcopQaUseWs')?.addEventListener('change', (e) => { state.qa.useWorkingSet = e.target.checked; });
        rootEl.querySelector('#pcopQaStream')?.addEventListener('change', (e) => {
            state.qa.useStreaming = e.target.checked;
            state.qa.streamingOverridden = true;
        });
        rootEl.querySelectorAll('[data-starter-prompt-idx]').forEach((btn) => {
            btn.addEventListener('click', () => {
                const idx = Number(btn.getAttribute('data-starter-prompt-idx'));
                const starter = STARTER_PROMPTS[idx];
                if (!starter) return;
                state.qa.prompt = trCop(starter.labelKey);
                runQaAnalysis();
            });
        });
        rootEl.querySelector('#pcopQaClearBtn')?.addEventListener('click', clearQaConversation);
        rootEl.querySelector('#pcopQaStopBtn')?.addEventListener('click', () => abortStream('qa'));
        rootEl.querySelector('#pcopQaSubmitBtn')?.addEventListener('click', runQaAnalysis);
        rootEl.querySelector('#pcopCopyQaAnswerBtn')?.addEventListener('click', async () => {
            const latest = getLatestAssistantTurn();
            const textToCopy = latest ? String(latest.content || '') : String(state.qa.result?.results || state.qa.result?.answer || '');
            const ok = await copyText(textToCopy);
            if (ok) {
                PBWorkbench.showToast(trCop('copySuccess'), 'success', 2200);
            } else {
                PBWorkbench.showToast(trCop('copyFail'), 'error');
            }
        });
        const qaFbMount = rootEl.querySelector('#pcopQaFeedbackMount');
        const latestTurn = getLatestCompletedAssistantTurn();
        if (qaFbMount && latestTurn && !state.qa.streaming) {
            const firstPin = state.pinnedDocs[0];
            mountM8Feedback(qaFbMount, {
                sourceSurface: 'pm_search',
                projectId: state.projectId,
                sourceId: state.search.sourceFilter || state.sourceId,
                branch: getSafeBranch(state.search.branchFilter || state.branch),
                docKey: firstPin?.docKey || undefined,
                docVersion: firstPin?.version && firstPin.version !== 'latest' ? firstPin.version : undefined,
                queryText: state.qa.lastQuery,
                aiAnswer: String(latestTurn.content || ''),
                providerUsed: latestTurn.providerUsed || '',
                modelUsed: latestTurn.modelUsed || '',
                appliedLearnedRules: latestTurn.appliedRules || []
            });
        }
    }

    // Tab 2 bindings
    if (state.activeTab === 'doc') {
        rootEl.querySelector('#pcopDocTemplate')?.addEventListener('change', (e) => {
            const rawVal = String(e.target.value || '').trim();
            if (rawVal.startsWith('tpl:')) {
                const tplId = rawVal.slice(4);
                const tplObj = findProjectTemplateById(tplId);
                state.doc.templateId = tplId;
                state.doc.templateKey = tplObj?.template_key || tplObj?.doc_role || state.doc.templateKey || 'prd';
            } else {
                state.doc.templateId = '';
                state.doc.templateKey = rawVal || 'prd';
            }
            if (state.doc.result) render();
        });
        rootEl.querySelector('#pcopDocIncludeSource')?.addEventListener('change', (e) => { state.doc.includeSourceCode = e.target.checked; });
        rootEl.querySelector('#pcopDocUseWs')?.addEventListener('change', (e) => { state.doc.useWorkingSet = e.target.checked; });
        rootEl.querySelector('#pcopDocStream')?.addEventListener('change', (e) => {
            state.doc.useStreaming = e.target.checked;
            state.doc.streamingOverridden = true;
        });
        const docTa = rootEl.querySelector('#pcopDocPrompt');
        docTa?.addEventListener('input', (e) => { state.doc.prompt = e.target.value; });
        docTa?.addEventListener('keydown', (e) => {
            if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
                e.preventDefault();
                runGeneratePmDoc();
            }
        });
        rootEl.querySelector('#pcopDocSaveAs')?.addEventListener('change', (e) => {
            state.doc.saveAsDoc = e.target.checked;
            render();
        });
        rootEl.querySelector('#pcopDocSaveKey')?.addEventListener('input', (e) => { state.doc.docKey = e.target.value; });
        rootEl.querySelector('#pcopDocSaveTitle')?.addEventListener('input', (e) => { state.doc.title = e.target.value; });
        rootEl.querySelector('#pcopDocSaveFolder')?.addEventListener('input', (e) => { state.doc.folderPath = e.target.value; });
        rootEl.querySelector('#pcopDocSaveSummary')?.addEventListener('input', (e) => { state.doc.changeSummary = e.target.value; });
        rootEl.querySelector('#pcopDocStopBtn')?.addEventListener('click', () => abortStream('doc'));
        rootEl.querySelector('#pcopDocGenerateBtn')?.addEventListener('click', () => runGeneratePmDoc());
        rootEl.querySelector('#pcopContinueDocBtn')?.addEventListener('click', () => {
            const currentDoc = String(state.doc.result?.document || '');
            if (currentDoc.trim()) {
                runGeneratePmDoc({ continueFromText: currentDoc });
            }
        });
        rootEl.querySelector('#pcopCopyDocMdBtn')?.addEventListener('click', async () => {
            const ok = await copyText(String(state.doc.result?.document || ''));
            if (ok) {
                PBWorkbench.showToast('Đã sao chép Markdown tài liệu.', 'success', 2200);
            } else {
                PBWorkbench.showToast('Sao chép thất bại: Clipboard không khả dụng', 'error');
            }
        });
        rootEl.querySelector('#pcopExportDocViaTemplateBtn')?.addEventListener('click', exportDocViaTemplate);
        const docFbMount = rootEl.querySelector('#pcopDocFeedbackMount');
        if (docFbMount && state.doc.result && !state.doc.streaming) {
            const savedKey = state.doc.result?.saved_doc?.doc_key || state.doc.docKey || state.pinnedDocs[0]?.docKey;
            mountM8Feedback(docFbMount, {
                sourceSurface: 'copilot',
                projectId: state.projectId,
                sourceId: state.search.sourceFilter || state.sourceId,
                branch: getSafeBranch(state.search.branchFilter || state.branch),
                docKey: savedKey || undefined,
                queryText: state.doc.lastPrompt,
                aiAnswer: String(state.doc.result.document || ''),
                providerUsed: state.doc.result.provider_used || '',
                modelUsed: state.doc.result.model_used || '',
                appliedLearnedRules: state.doc.result.applied_learned_rules || []
            });
        }
    }

    // Tab 3 bindings
    if (state.activeTab === 'qc') {
        rootEl.querySelectorAll('[data-qc-mode]').forEach((btn) => {
            btn.addEventListener('click', () => {
                const mode = btn.getAttribute('data-qc-mode');
                if (mode && mode !== state.qc.mode) {
                    state.qc.mode = mode;
                    render();
                }
            });
        });
        rootEl.querySelector('#pcopQcDocSelect')?.addEventListener('change', async (e) => {
            state.qc.docKey = e.target.value;
            if (state.qc.docKey) {
                const vers = await ensureDocVersionsLoaded(state.qc.docKey);
                if (vers.length >= 2) {
                    state.qc.toVersion = vers[0];
                    state.qc.fromVersion = vers[1];
                    state.qc.docVersion = vers[0];
                } else if (vers.length === 1) {
                    state.qc.docVersion = vers[0];
                    state.qc.toVersion = vers[0];
                }
            }
            render();
        });
        rootEl.querySelector('#pcopQcDocVersion')?.addEventListener('input', (e) => { state.qc.docVersion = e.target.value; });
        rootEl.querySelector('#pcopQcFromVer')?.addEventListener('input', (e) => { state.qc.fromVersion = e.target.value; });
        rootEl.querySelector('#pcopQcToVer')?.addEventListener('input', (e) => { state.qc.toVersion = e.target.value; });
        rootEl.querySelector('#pcopQcMaxCases')?.addEventListener('input', (e) => { state.qc.maxCases = Number(e.target.value) || 15; });
        rootEl.querySelector('#pcopQcPrompt')?.addEventListener('input', (e) => { state.qc.prompt = e.target.value; });
        rootEl.querySelector('#pcopQcTemplateSelect')?.addEventListener('change', (e) => {
            state.qc.templateId = String(e.target.value || '').trim();
        });
        rootEl.querySelector('#pcopQcIncludeSource')?.addEventListener('change', (e) => { state.qc.includeSourceCode = e.target.checked; });
        rootEl.querySelector('#pcopQcUseWs')?.addEventListener('change', (e) => { state.qc.useWorkingSet = e.target.checked; });
        rootEl.querySelector('#pcopQcStream')?.addEventListener('change', (e) => {
            state.qc.useStreaming = e.target.checked;
            state.qc.streamingOverridden = true;
        });
        rootEl.querySelector('#pcopQcStopBtn')?.addEventListener('click', () => abortStream('qc'));
        rootEl.querySelector('#pcopQcGenerateBtn')?.addEventListener('click', runGenerateQcTestcases);

        rootEl.querySelector('#pcopQcSelectAllBtn')?.addEventListener('click', () => {
            state.qc.selectedIndices = new Set(state.qc.testcases.map((_, i) => i));
            render();
        });
        rootEl.querySelector('#pcopQcDeselectAllBtn')?.addEventListener('click', () => {
            state.qc.selectedIndices.clear();
            render();
        });
        rootEl.querySelector('#pcopQcMasterCb')?.addEventListener('change', (e) => {
            if (e.target.checked) {
                state.qc.selectedIndices = new Set(state.qc.testcases.map((_, i) => i));
            } else {
                state.qc.selectedIndices.clear();
            }
            render();
        });
        rootEl.querySelectorAll('.pcop-tc-cb').forEach((cb) => {
            cb.addEventListener('change', (e) => {
                const idx = Number(cb.getAttribute('data-tc-idx'));
                if (e.target.checked) state.qc.selectedIndices.add(idx);
                else state.qc.selectedIndices.delete(idx);
                render();
            });
        });

        rootEl.querySelector('#pcopQcCycleSelect')?.addEventListener('change', (e) => { state.qc.selectedCycleId = e.target.value; });
        rootEl.querySelector('#pcopQcToggleQuickCycleBtn')?.addEventListener('click', () => {
            state.qc.quickCycleOpen = !state.qc.quickCycleOpen;
            render();
        });
        rootEl.querySelector('#pcopQuickCycleName')?.addEventListener('input', (e) => { state.qc.quickCycleName = e.target.value; });
        rootEl.querySelector('#pcopQuickCycleTag')?.addEventListener('input', (e) => { state.qc.quickCycleTag = e.target.value; });
        rootEl.querySelector('#pcopQuickCycleSubmitBtn')?.addEventListener('click', createQuickUatCycle);
        rootEl.querySelector('#pcopQuickCycleCancelBtn')?.addEventListener('click', () => {
            state.qc.quickCycleOpen = false;
            render();
        });
        rootEl.querySelector('#pcopQcPushUatBtn')?.addEventListener('click', pushSelectedToUatCycle);
        rootEl.querySelector('#pcopQcToggleSaveSetBtn')?.addEventListener('click', () => {
            state.qc.saveSetOpen = !state.qc.saveSetOpen;
            if (state.qc.saveSetOpen) {
                if (!state.qc.saveSetAuthor) state.qc.saveSetAuthor = getCurrentActorName();
                if (!state.qc.saveSetTitle) {
                    state.qc.saveSetTitle = state.qc.docKey ? `Testcases - ${state.qc.docKey}` : `AI Testcases - ${state.projectId}`;
                }
            }
            render();
        });
        rootEl.querySelector('#pcopQcSaveSetAuthor')?.addEventListener('input', (e) => { state.qc.saveSetAuthor = e.target.value; });
        rootEl.querySelector('#pcopQcSaveSetTitle')?.addEventListener('input', (e) => { state.qc.saveSetTitle = e.target.value; });
        rootEl.querySelector('#pcopQcSaveSetSubmitBtn')?.addEventListener('click', saveTestcasesAsMemberSet);
        rootEl.querySelector('#pcopQcSaveSetCancelBtn')?.addEventListener('click', () => {
            state.qc.saveSetOpen = false;
            render();
        });
        rootEl.querySelector('#pcopQcOpenCompareBtn')?.addEventListener('click', navigateToQcCompare);
        rootEl.querySelector('#pcopQcExportXlsxBtn')?.addEventListener('click', exportTestcasesXlsx);
        rootEl.querySelector('#pcopQcCopyMdBtn')?.addEventListener('click', copyTestcasesMarkdownGherkin);

        const qcFbMount = rootEl.querySelector('#pcopQcFeedbackMount');
        if (qcFbMount && state.qc.result) {
            mountM8Feedback(qcFbMount, {
                sourceSurface: 'qa_testcase_gen',
                projectId: state.projectId,
                sourceId: state.search.sourceFilter || state.sourceId,
                branch: getSafeBranch(state.search.branchFilter || state.branch),
                docKey: state.qc.docKey || state.pinnedDocs[0]?.docKey || undefined,
                docVersion: (state.qc.mode === 'doc_diff' ? state.qc.toVersion : state.qc.docVersion) || undefined,
                queryText: state.qc.prompt || `${state.qc.mode}:${state.qc.docKey}`,
                aiAnswer: `Generated ${state.qc.testcases.length} QC testcases`,
                providerUsed: state.qc.result.provider_used || '',
                modelUsed: state.qc.result.model_used || '',
                appliedLearnedRules: state.qc.result.applied_learned_rules || []
            });
        }
    }
}

// =========================================================================
// Lifecycle: mount / activate / init / onActivate
// =========================================================================

function ensureSubscribersBound() {
    if (subscribersBound) return;
    subscribersBound = true;

    PBWorkbench.subscribeContext((nextCtx) => {
        const nextProj = nextCtx?.projectId || 'default';
        const nextSrc = nextCtx?.sourceId || '';
        const nextBr = getSafeBranch(nextCtx?.branch);
        const projChanged = nextProj !== state.projectId;

        state.projectId = nextProj;
        state.sourceId = nextSrc;
        state.branch = nextBr;
        syncBranchOptionsFromHeader();

        if (projChanged) {
            abortStream('qa');
            abortStream('doc');
            abortStream('qc');
            state.search.sourceFilter = nextSrc;
            state.search.branchFilter = nextBr;
            state.pinnedDocs = [];
            state.projectDocs = [];
            state.docVersionsCache.clear();
            state.projectTemplates = state.templatesCache.get(nextProj) || [];
            state.doc.templateId = '';
            state.qc.templateId = '';
            state.qc.stoppedByUser = false;
            state.qc.streamText = '';
            state.qc.streamPhase = '';
            state.qc.streamProgress = 0;
            state.qc.streamMeta = null;
            state.qc.saveSetOpen = false;
            state.qc.lastSavedSetId = '';
            state.qc.uatCycles = [];
            state.qc.selectedCycleId = '';
            loadQaThreadFromStorage(nextProj);
        }

        const tabEl = hostTabEl || document.getElementById('copilotTab');
        if (tabEl && tabEl.classList.contains('active') && mounted) {
            renderTopMetaOnly();
            if (projChanged) {
                loadSourcesAndDocs();
            }
        }
    });

    if (typeof window !== 'undefined') {
        window.addEventListener('pb:doc-scope-changed', () => {
            if (mounted) renderTopMetaOnly();
        });
        window.addEventListener('pb:locale-changed', () => {
            if (rootEl) render();
        });
        const abortAllActiveStreams = () => {
            abortStream('qa');
            abortStream('doc');
            abortStream('qc');
        };
        window.addEventListener('pagehide', abortAllActiveStreams);
        window.addEventListener('beforeunload', abortAllActiveStreams);
    }
    if (typeof document !== 'undefined') {
        document.addEventListener('click', (event) => {
            if (!state.qa.retrievalPopoverOpen) return;
            const target = event.target;
            if (!target || !target.closest || !target.closest('.pcop-retrieval-wrap')) {
                setRetrievalPopoverOpen(false);
            }
        });
    }
}

function applyContextSnapshot(ctxInput = null) {
    const ctx = (ctxInput && ctxInput.projectId) ? ctxInput : (ctxInput?.context || PBWorkbench.getContext());
    const nextProj = ctx?.projectId || 'default';
    const projChanged = nextProj !== state.projectId;
    state.projectId = nextProj;
    state.sourceId = ctx?.sourceId || '';
    state.branch = getSafeBranch(ctx?.branch);
    if (projChanged || !state.search.branchFilter) {
        state.search.sourceFilter = state.sourceId;
        state.search.branchFilter = state.branch;
    }
    syncBranchOptionsFromHeader();
    if (projChanged) {
        loadQaThreadFromStorage(nextProj);
    }
    return projChanged;
}

export async function mount(container, ctx = {}) {
    hostTabEl = container?.id === 'copilotTab' ? container : (document.getElementById('copilotTab') || container);
    rootEl = resolveMountTarget(container);
    if (!rootEl) return;

    ensureSubscribersBound();
    const projChanged = applyContextSnapshot(ctx);
    if (!projChanged && state.qa.thread.length === 0) {
        loadQaThreadFromStorage(state.projectId);
    }
    mounted = true;
    render();
}

export async function activate(container, ctx = {}) {
    if (!mounted || !rootEl) {
        await mount(container, ctx);
    } else {
        applyContextSnapshot(ctx);
    }

    const sp = ctx?.searchParams || (typeof window !== 'undefined' ? new URLSearchParams(window.location.search) : null);
    const tabParam = sp?.get('tab');
    if (tabParam && ['qa', 'doc', 'qc'].includes(tabParam)) {
        state.activeTab = tabParam;
    }

    render();
    await Promise.allSettled([
        loadAiSettings(),
        loadSourcesAndDocs()
    ]);
}

export async function init({ container, context } = {}) {
    await mount(container, { context });
}

export async function onActivate(payload = {}) {
    await activate(payload.container || document.getElementById('copilotTab'), payload);
}

PBWorkbench.registerTabHooks('copilotTab', onActivate);

export default { mount, activate, init, onActivate };
