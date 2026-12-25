/**
 * ProjectBrain v3.1 — Lightweight Offline i18n Dictionary (`i18n.js`)
 *
 * Supports `vi` (default), `en`, and `ja` keyed off `localStorage.getItem('pb_locale')`
 * (or `account.ui_preferences_json.locale`), with live locale switching via
 * `setLocale(lang)`, `document.documentElement.lang` syncing, and `pb:locale-changed`
 * window custom event dispatch. Covers shell nav, top bar, Portal, PM Hub, DMS, BA, QC,
 * and AI Learning labels cleanly.
 */

import { PBWorkbench } from './workbench_bridge.js';

export const SUPPORTED_LOCALES = [
    { code: 'en', label: 'English', nativeLabel: 'English', flag: 'EN' },
    { code: 'vi', label: 'Vietnamese', nativeLabel: 'Tiếng Việt', flag: 'VI' },
    { code: 'ja', label: 'Japanese', nativeLabel: '日本語', flag: 'JA' }
];

const VALID_LOCALE_CODES = new Set(SUPPORTED_LOCALES.map(item => item.code));
const LOCALE_STORAGE_KEY = 'pb_locale';

export const DICTIONARY = {
    en: {
        // Common
        'common.loading': 'Loading...',
        'common.refresh': 'Refresh',
        'common.download': 'Download',
        'common.save': 'Save',
        'common.cancel': 'Cancel',
        'common.close': 'Close',
        'common.submit': 'Submit',
        'common.search': 'Search',
        'common.filter': 'Filter',
        'common.branch': 'Branch',
        'common.project': 'Project',
        'common.owner': 'Owner',
        'common.status': 'Status',
        'common.severity': 'Severity',
        'common.actions': 'Actions',
        'common.empty': 'No items found.',
        'common.error': 'An unexpected error occurred.',
        'common.retry': 'Retry',
        'common.language': 'Language',
        'common.all': 'All',
        'common.none': 'None',
        'common.updatedAt': 'Updated',
        'common.createdAt': 'Created',
        'common.charsCount': '{count} / {max} characters',

        // PM Release Hub (M6)
        'pm.title': 'PM Release Hub',
        'pm.subtitle': 'Segmented P0–P3 release readiness gate, governed waivers, automated release notes, risk radar, and jailed Office exports.',
        'pm.tab.gate': 'Release Readiness Gate',
        'pm.tab.notes': 'Auto Release Notes',
        'pm.tab.radar': 'Risk & Drift Radar',
        'pm.tab.exports': 'Office Export Hub',
        'pm.gate.evaluate': 'Evaluate Gate',
        'pm.gate.releaseTag': 'Release Tag',
        'pm.gate.prevReleaseTag': 'Previous Release Tag',
        'pm.gate.score': 'Readiness Score',
        'pm.gate.verdict.go': 'GO',
        'pm.gate.verdict.goWaivers': 'GO (With {count} Waivers)',
        'pm.gate.verdict.conditional': 'CONDITIONAL GO',
        'pm.gate.verdict.noGo': 'NO-GO',
        'pm.gate.trendVsPrev': 'vs {tag}',
        'pm.gate.uatSegmented': 'Segmented UAT Progress (P0–P3)',
        'pm.gate.blockedPct': 'Blocked Rate',
        'pm.gate.qcSignoff': 'Internal QC Sign-Off',
        'pm.gate.clientSignoff': 'Client UAT Sign-Off',
        'pm.gate.pending': 'Pending',
        'pm.gate.signedBy': 'Signed by',
        'pm.gate.blockers': 'Release Blockers',
        'pm.gate.noBlockers': 'No release blockers detected.',
        'pm.gate.waivers': 'Governed Waivers',
        'pm.gate.noWaivers': 'No active waivers for this release.',
        'pm.gate.createWaiver': 'Create Waiver',
        'pm.gate.waived': 'Waived',
        'pm.gate.breakdown': 'Score Dimensions',
        'pm.waiver.modalTitle': 'Create Governed Release Waiver',
        'pm.waiver.blockerKey': 'Blocker Key',
        'pm.waiver.reason': 'Justification / Reason',
        'pm.waiver.mitigation': 'Mitigation Plan',
        'pm.waiver.expiresAt': 'Expires At',
        'pm.waiver.dualNotice': 'Critical blockers require dual sign-off from a different Tech Lead or Admin account.',
        'pm.waiver.coApprover': 'Co-Approver Username (Tech Lead / Admin)',
        'pm.waiver.coNotes': 'Co-Approval Notes',
        'pm.waiver.submit': 'Approve & Record Waiver',
        'pm.notes.title': 'Automated Release Notes & Client Summary',
        'pm.notes.generate': 'Generate Release Notes',
        'pm.notes.generating': 'Generating...',
        'pm.notes.saveAsDoc': 'Save as Versioned Document (doc_role: release_notes)',
        'pm.notes.docKey': 'Document Key (optional)',
        'pm.notes.tabTechnical': 'Technical Release Notes',
        'pm.notes.tabClient': 'Client Summary (client_visible)',
        'pm.notes.feedbackTitle': 'AI Output Feedback & Attribution',
        'pm.radar.title': 'Risk & Drift Radar',
        'pm.radar.staleDocs': 'Stale Documents',
        'pm.radar.driftedContracts': 'Drifted Contracts',
        'pm.radar.untestedP0': 'Untested P0 Requirements',
        'pm.radar.openCriticalRcas': 'Open Critical RCAs',
        'pm.radar.needsRevalidation': 'M8 Rules Needing Revalidation',
        'pm.radar.staleTranslations': 'Stale Translations',
        'pm.radar.outdatedFeedback': 'Outdated-Doc Feedback',
        'pm.exports.title': 'Project-Jailed Office Export Hub',
        'pm.exports.generateBtn': 'Generate Exports',
        'pm.exports.generating': 'Exporting...',
        'pm.exports.docx': 'Architecture Spec (.docx)',
        'pm.exports.xlsx': 'Traceability Matrix (.xlsx)',
        'pm.exports.pptx': 'Executive Deck (.pptx)',
        'pm.exports.wiki': 'Wiki Markdown (.md)',
        'pm.exports.availableFiles': 'Available Project Exports',
        'pm.exports.noFiles': 'No export files generated yet for this project.',
        'pm.portalRestricted': 'PM Release Hub is restricted to internal project members.',

        // Client / Executive Portal (M7)
        'portal.title': 'Client & Executive Portal',
        'portal.subtitle': 'Approved deliverables, release progress, client summaries, downloadable release packs, and UAT sign-off.',
        'portal.nav.overview': 'Release Health & UAT',
        'portal.nav.docs': 'Approved Documents',
        'portal.nav.notes': 'Release Notes',
        'portal.nav.signoff': 'UAT Sign-Off',
        'portal.health.title': 'Executive Release Health',
        'portal.health.uatProgress': 'UAT Verification Progress',
        'portal.health.overallPass': 'Overall Pass Rate',
        'portal.health.approvedDocsCount': 'Approved Documents',
        'portal.health.signoffReadyCount': 'Cycles Ready for Sign-Off',
        'portal.health.downloadPack': 'Download Release Pack (.zip)',
        'portal.health.downloadingPack': 'Preparing Release Pack...',
        'portal.docs.title': 'Approved Deliverables',
        'portal.docs.searchPlaceholder': 'Search approved documents...',
        'portal.docs.selectPrompt': 'Select an approved document from the list to read its contents, download, or leave client feedback.',
        'portal.docs.downloadMd': 'Download Markdown (.md)',
        'portal.docs.downloadDocx': 'Download Word (.docx)',
        'portal.docs.approvedBadge': 'Approved',
        'portal.docs.empty': 'No approved documents are currently published for this project.',
        'portal.comments.title': 'Client Comments',
        'portal.comments.visibilityNotice': 'Visible to client & project delivery team (client_visible)',
        'portal.comments.placeholder': 'Add a question, clarification, or acceptance note (max 4,000 characters)...',
        'portal.comments.post': 'Post Comment',
        'portal.comments.empty': 'No client comments on this document version yet.',
        'portal.notes.title': 'Client Release Summaries',
        'portal.notes.empty': 'No client release summaries have been published yet.',
        'portal.signoff.title': 'Client UAT Acceptance Sign-Off',
        'portal.signoff.subtitle': 'Review completed UAT cycles and record your official acceptance decision.',
        'portal.signoff.approve': 'Approve',
        'portal.signoff.conditional': 'Conditional',
        'portal.signoff.reject': 'Reject',
        'portal.signoff.notesPlaceholder': 'Optional sign-off remarks or conditions (max 2,000 characters)...',
        'portal.signoff.submit': 'Submit Client Sign-Off',
        'portal.signoff.locked': 'Signed & Locked',
        'portal.signoff.lockedHint': 'Client sign-off is immutable once submitted. A new regression cycle must be cloned to re-sign.',
        'portal.signoff.notReady': 'Waiting for internal QC sign-off readiness.',
        'portal.signoff.empty': 'No UAT cycles are available in this project yet.',
        'portal.feedback.title': 'Report an Issue or Suggestion',
        'portal.feedback.hint': 'Spotted inaccurate information in a deliverable or summary? Submit a client correction for review.',

        // DMS, BA, QC, Learning labels (shared dictionary coverage)
        'dms.title': 'Document Hub',
        'dms.status.active': 'Active',
        'dms.status.draft': 'Draft',
        'dms.status.in_review': 'In Review',
        'dms.status.approved': 'Approved',
        'dms.status.archived': 'Archived',
        'dms.action.approve': 'Approve',
        'dms.action.requestChanges': 'Request Changes',
        'dms.action.publish': 'Publish',
        'dms.action.rollback': 'Rollback',
        'ba.title': 'BA Workspace & RTM',
        'ba.requirements': 'Requirements Registry',
        'ba.rtm': 'Traceability Matrix (RTM)',
        'ba.specStudio': 'Spec Studio Copilot',
        'ba.reanchor': 'Re-anchor Links',
        'qc.title': 'QC Workbench & UAT',
        'qc.workbench': 'QC Workbench',
        'qc.uatCycles': 'UAT Cycles',
        'qc.rcaTriage': 'RCA Triage Board',
        'qc.diffToTests': 'Diff-to-Testcase',
        'learning.title': 'AI Feedback & Learning Hub',
        'learning.reviewQueue': 'Review Queue',
        'learning.rulesRegistry': 'Learned Rules Registry',
        'learning.attributionLedger': 'Attribution Ledger',
        'learning.reportIssue': 'Report Issue / Suggest Correction',

        // Shell, Topbar & Home (UX-SHELL-NAV)
        'shell.searchPlaceholder': 'Search docs, code, actions...',
        'shell.quickConnect': 'Connect CodeVista',
        'shell.quickGateway': 'AI Gateway · Mac Mini',
        'shell.newProject': 'New',
        'shell.moreNav': 'More (Advanced tools)',
        'shell.previewRole': 'Preview by Role',
        'shell.profileKeys': 'Account & API Keys',
        'shell.quickGuide': 'Quick Guide',
        'shell.signOut': 'Sign Out',
        'shell.contextLabel': 'Source, Branch & Document Scope',
        'shell.source': 'Source',
        'shell.branch': 'Branch',
        'shell.legacyOverviewSummary': 'System technical details (CLI, Hardware & Memory Sectors)',
        'shell.toggleSidebar': 'Toggle navigation sidebar',
        'shell.themeToggle': 'Switch color theme',
        'shell.notifications': 'Notifications',
        'shell.selectedProject': 'Active project',

        // Quality Assurance, Compare, Translation Studio & Template Hub
        'nav.section.quality_assurance': 'Quality & Tools',
        'nav.btnTabQcCompare': 'Compare Test Cases',
        'nav.btnTabTranslate': 'Translation Studio',
        'nav.btnTabTemplates': 'Template Hub',
        'role.qc': 'QC / Tester',
        'role.qcShort': 'QC / Tester',
        'qc.compare': 'Compare Test Cases',
        'translate.title': 'Translation Studio',
        'templates.title': 'Template Hub'
    },

    vi: {
        // Common
        'common.loading': 'Đang tải...',
        'common.refresh': 'Làm mới',
        'common.download': 'Tải xuống',
        'common.save': 'Lưu',
        'common.cancel': 'Hủy',
        'common.close': 'Đóng',
        'common.submit': 'Gửi',
        'common.search': 'Tìm kiếm',
        'common.filter': 'Lọc',
        'common.branch': 'Nhánh',
        'common.project': 'Dự án',
        'common.owner': 'Người phụ trách',
        'common.status': 'Trạng thái',
        'common.severity': 'Mức độ',
        'common.actions': 'Thao tác',
        'common.empty': 'Không có dữ liệu.',
        'common.error': 'Đã xảy ra lỗi ngoài ý muốn.',
        'common.retry': 'Thử lại',
        'common.language': 'Ngôn ngữ',
        'common.all': 'Tất cả',
        'common.none': 'Không có',
        'common.updatedAt': 'Cập nhật',
        'common.createdAt': 'Ngày tạo',
        'common.charsCount': '{count} / {max} ký tự',

        // PM Release Hub (M6)
        'pm.title': 'Trung tâm Phát hành PM',
        'pm.subtitle': 'Cổng đánh giá phát hành phân tầng P0–P3, miễn trừ có kiểm soát, ghi chú phát hành tự động, radar rủi ro và xuất tài liệu Office.',
        'pm.tab.gate': 'Cổng Phát hành (Gate)',
        'pm.tab.notes': 'Ghi chú Phát hành',
        'pm.tab.radar': 'Radar Rủi ro & Trôi lệch',
        'pm.tab.exports': 'Trung tâm Xuất Office',
        'pm.gate.evaluate': 'Đánh giá Gate',
        'pm.gate.releaseTag': 'Nhãn Phát hành',
        'pm.gate.prevReleaseTag': 'Nhãn Bản trước',
        'pm.gate.score': 'Điểm Sẵn sàng',
        'pm.gate.verdict.go': 'ĐẠT (GO)',
        'pm.gate.verdict.goWaivers': 'ĐẠT (Kèm {count} Miễn trừ)',
        'pm.gate.verdict.conditional': 'ĐẠT CÓ ĐIỀU KIỆN',
        'pm.gate.verdict.noGo': 'CHƯA ĐẠT (NO-GO)',
        'pm.gate.trendVsPrev': 'so với {tag}',
        'pm.gate.uatSegmented': 'Tiến độ UAT theo Mức độ (P0–P3)',
        'pm.gate.blockedPct': 'Tỷ lệ Bị chặn',
        'pm.gate.qcSignoff': 'Xác nhận QC Nội bộ',
        'pm.gate.clientSignoff': 'Xác nhận UAT Khách hàng',
        'pm.gate.pending': 'Chờ xác nhận',
        'pm.gate.signedBy': 'Người ký',
        'pm.gate.blockers': 'Các Hạng mục Chặn Phát hành',
        'pm.gate.noBlockers': 'Không có hạng mục chặn phát hành nào.',
        'pm.gate.waivers': 'Danh sách Miễn trừ (Waivers)',
        'pm.gate.noWaivers': 'Chưa có miễn trừ nào cho bản phát hành này.',
        'pm.gate.createWaiver': 'Tạo Miễn trừ',
        'pm.gate.waived': 'Đã miễn trừ',
        'pm.gate.breakdown': 'Thành phần Điểm số',
        'pm.waiver.modalTitle': 'Cấp Miễn trừ Phát hành Có Kiểm soát',
        'pm.waiver.blockerKey': 'Mã Hạng mục Chặn',
        'pm.waiver.reason': 'Lý do Miễn trừ',
        'pm.waiver.mitigation': 'Kế hoạch Giảm thiểu Rủi ro',
        'pm.waiver.expiresAt': 'Ngày Hết hạn',
        'pm.waiver.dualNotice': 'Hạng mục mức Critical bắt buộc ký kép từ một tài khoản Tech Lead hoặc Admin khác.',
        'pm.waiver.coApprover': 'Tài khoản Đồng phê duyệt (Tech Lead / Admin)',
        'pm.waiver.coNotes': 'Ghi chú Đồng phê duyệt',
        'pm.waiver.submit': 'Phê duyệt & Lưu Miễn trừ',
        'pm.notes.title': 'Trình tạo Ghi chú Phát hành & Tóm tắt Khách hàng',
        'pm.notes.generate': 'Tạo Ghi chú Phát hành',
        'pm.notes.generating': 'Đang tổng hợp...',
        'pm.notes.saveAsDoc': 'Lưu thành Tài liệu Phiên bản (doc_role: release_notes)',
        'pm.notes.docKey': 'Mã Tài liệu (tùy chọn)',
        'pm.notes.tabTechnical': 'Bản Kỹ thuật',
        'pm.notes.tabClient': 'Tóm tắt Khách hàng (client_visible)',
        'pm.notes.feedbackTitle': 'Đánh giá AI & Truy vết Quy tắc',
        'pm.radar.title': 'Radar Rủi ro & Trôi lệch Hợp đồng',
        'pm.radar.staleDocs': 'Tài liệu Lỗi thời',
        'pm.radar.driftedContracts': 'Hợp đồng API Trôi lệch',
        'pm.radar.untestedP0': 'Yêu cầu P0 Chưa kiểm thử',
        'pm.radar.openCriticalRcas': 'Sự cố RCA Critical Đang mở',
        'pm.radar.needsRevalidation': 'Quy tắc M8 Cần Tái thẩm định',
        'pm.radar.staleTranslations': 'Bản dịch Lỗi thời',
        'pm.radar.outdatedFeedback': 'Góp ý Tài liệu Lỗi thời',
        'pm.exports.title': 'Trung tâm Xuất Tài liệu Office (Theo Dự án)',
        'pm.exports.generateBtn': 'Xuất Bộ Tài liệu',
        'pm.exports.generating': 'Đang xuất...',
        'pm.exports.docx': 'Đặc tả Kiến trúc (.docx)',
        'pm.exports.xlsx': 'Ma trận Truy vết (.xlsx)',
        'pm.exports.pptx': 'Slide Tổng quan (.pptx)',
        'pm.exports.wiki': 'Wiki Markdown (.md)',
        'pm.exports.availableFiles': 'Tệp Xuất Hiện có của Dự án',
        'pm.exports.noFiles': 'Chưa có tệp xuất nào cho dự án này.',
        'pm.portalRestricted': 'Trung tâm Phát hành PM chỉ dành cho thành viên nội bộ dự án.',

        // Client / Executive Portal (M7)
        'portal.title': 'Cổng Khách hàng & Điều hành',
        'portal.subtitle': 'Tài liệu đã phê duyệt, tiến độ nghiệm thu UAT, tóm tắt phát hành, gói bàn giao ZIP và xác nhận UAT.',
        'portal.nav.overview': 'Tổng quan & Tiến độ UAT',
        'portal.nav.docs': 'Tài liệu Đã duyệt',
        'portal.nav.notes': 'Ghi chú Phát hành',
        'portal.nav.signoff': 'Nghiệm thu UAT',
        'portal.health.title': 'Sức khỏe Phát hành (Executive)',
        'portal.health.uatProgress': 'Tiến độ Kiểm thử UAT',
        'portal.health.overallPass': 'Tỷ lệ Đạt Chung',
        'portal.health.approvedDocsCount': 'Tài liệu Đã duyệt',
        'portal.health.signoffReadyCount': 'Chu kỳ Chờ Nghiệm thu',
        'portal.health.downloadPack': 'Tải Gói Phát hành (.zip)',
        'portal.health.downloadingPack': 'Đang đóng gói ZIP...',
        'portal.docs.title': 'Tài liệu Bàn giao Đã duyệt',
        'portal.docs.searchPlaceholder': 'Tìm tài liệu đã duyệt...',
        'portal.docs.selectPrompt': 'Chọn một tài liệu đã phê duyệt ở danh sách bên trái để đọc nội dung, tải xuống hoặc gửi bình luận.',
        'portal.docs.downloadMd': 'Tải Markdown (.md)',
        'portal.docs.downloadDocx': 'Tải Word (.docx)',
        'portal.docs.approvedBadge': 'Đã duyệt',
        'portal.docs.empty': 'Chưa có tài liệu nào được phê duyệt và xuất bản cho dự án này.',
        'portal.comments.title': 'Bình luận Khách hàng',
        'portal.comments.visibilityNotice': 'Hiển thị với khách hàng & đội triển khai (client_visible)',
        'portal.comments.placeholder': 'Nhập câu hỏi, làm rõ hoặc ghi chú nghiệm thu (tối đa 4.000 ký tự)...',
        'portal.comments.post': 'Gửi Bình luận',
        'portal.comments.empty': 'Chưa có bình luận khách hàng nào cho phiên bản này.',
        'portal.notes.title': 'Tóm tắt Phát hành Dành cho Khách hàng',
        'portal.notes.empty': 'Chưa có bản tóm tắt phát hành nào được công bố.',
        'portal.signoff.title': 'Xác nhận Nghiệm thu UAT Khách hàng',
        'portal.signoff.subtitle': 'Xem lại kết quả chu kỳ UAT và gửi quyết định nghiệm thu chính thức.',
        'portal.signoff.approve': 'Chấp thuận (Approve)',
        'portal.signoff.conditional': 'Có điều kiện (Conditional)',
        'portal.signoff.reject': 'Từ chối (Reject)',
        'portal.signoff.notesPlaceholder': 'Ghi chú hoặc điều kiện nghiệm thu (tối đa 2.000 ký tự)...',
        'portal.signoff.submit': 'Gửi Xác nhận Nghiệm thu',
        'portal.signoff.locked': 'Đã ký & Khóa bất biến',
        'portal.signoff.lockedHint': 'Xác nhận UAT của khách hàng không thể sửa sau khi ký. Cần nhân bản chu kỳ mới nếu muốn ký lại.',
        'portal.signoff.notReady': 'Đang chờ QC nội bộ hoàn tất và mở cổng nghiệm thu.',
        'portal.signoff.empty': 'Chưa có chu kỳ UAT nào trong dự án này.',
        'portal.feedback.title': 'Góp ý / Báo sai Nội dung',
        'portal.feedback.hint': 'Phát hiện thông tin chưa chính xác trong tài liệu hoặc tóm tắt? Gửi góp ý để đội ngũ kiểm duyệt.',

        // DMS, BA, QC, Learning labels
        'dms.title': 'Kho Tài liệu (DMS)',
        'dms.status.active': 'Đang hiệu lực',
        'dms.status.draft': 'Bản nháp',
        'dms.status.in_review': 'Đang duyệt',
        'dms.status.approved': 'Đã duyệt',
        'dms.status.archived': 'Đã lưu trữ',
        'dms.action.approve': 'Phê duyệt',
        'dms.action.requestChanges': 'Yêu cầu Sửa',
        'dms.action.publish': 'Xuất bản',
        'dms.action.rollback': 'Khôi phục Phiên bản',
        'ba.title': 'Không gian BA & RTM',
        'ba.requirements': 'Danh mục Yêu cầu',
        'ba.rtm': 'Ma trận Truy vết (RTM)',
        'ba.specStudio': 'Spec Studio Copilot',
        'ba.reanchor': 'Neo lại Liên kết',
        'qc.title': 'Bàn làm việc QC & UAT',
        'qc.workbench': 'QC Workbench',
        'qc.uatCycles': 'Chu kỳ UAT',
        'qc.rcaTriage': 'Bảng Phân loại RCA',
        'qc.diffToTests': 'Sinh Test từ Diff',
        'learning.title': 'Trung tâm Tự học AI',
        'learning.reviewQueue': 'Hàng đợi Kiểm duyệt',
        'learning.rulesRegistry': 'Sổ Quy tắc Đã học',
        'learning.attributionLedger': 'Sổ Truy vết Trách nhiệm',
        'learning.reportIssue': 'Góp ý / Báo sai',

        // Shell, Topbar & Home (UX-SHELL-NAV)
        'shell.searchPlaceholder': 'Tìm tài liệu, mã nguồn, chức năng...',
        'shell.quickConnect': 'Kết nối CodeVista',
        'shell.quickGateway': 'AI Gateway · Mac Mini',
        'shell.newProject': 'Mới',
        'shell.moreNav': 'Mở rộng (Công cụ chuyên sâu)',
        'shell.previewRole': 'Xem thử theo Vai trò',
        'shell.profileKeys': 'Tài khoản & API Keys',
        'shell.quickGuide': 'Hướng dẫn nhanh',
        'shell.signOut': 'Đăng xuất',
        'shell.contextLabel': 'Ngữ cảnh Nguồn, Nhánh & Phạm vi tài liệu',
        'shell.source': 'Nguồn',
        'shell.branch': 'Nhánh',
        'shell.legacyOverviewSummary': 'Thông tin kỹ thuật hệ thống (CLI, Phần cứng & Memory Sectors)',
        'shell.toggleSidebar': 'Thu gọn / mở rộng thanh điều hướng',
        'shell.themeToggle': 'Chuyển giao diện sáng / tối',
        'shell.notifications': 'Thông báo',
        'shell.selectedProject': 'Dự án đang chọn',

        // Quality Assurance, Compare, Translation Studio & Template Hub
        'nav.section.quality_assurance': 'Kiểm thử & Công cụ',
        'nav.btnTabQcCompare': 'So sánh Test Case',
        'nav.btnTabTranslate': 'Dịch thuật',
        'nav.btnTabTemplates': 'Quản lý Template',
        'role.qc': 'Kiểm thử (QC / Tester)',
        'role.qcShort': 'QC / Tester',
        'qc.compare': 'So sánh Test Case',
        'translate.title': 'Dịch thuật',
        'templates.title': 'Quản lý Template'
    },

    ja: {
        // Common
        'common.loading': '読み込み中...',
        'common.refresh': '更新',
        'common.download': 'ダウンロード',
        'common.save': '保存',
        'common.cancel': 'キャンセル',
        'common.close': '閉じる',
        'common.submit': '送信',
        'common.search': '検索',
        'common.filter': '絞り込み',
        'common.branch': 'ブランチ',
        'common.project': 'プロジェクト',
        'common.owner': '担当者',
        'common.status': 'ステータス',
        'common.severity': '重要度',
        'common.actions': '操作',
        'common.empty': '該当する項目がありません。',
        'common.error': '予期しないエラーが発生しました。',
        'common.retry': '再試行',
        'common.language': '言語',
        'common.all': 'すべて',
        'common.none': 'なし',
        'common.updatedAt': '更新日時',
        'common.createdAt': '作成日時',
        'common.charsCount': '{count} / {max} 文字',

        // PM Release Hub (M6)
        'pm.title': 'PM リリースハブ',
        'pm.subtitle': 'P0–P3 段階別リリース判定ゲート、承認制ウェイバー、自動リリースノート、リスクレーダー、Office エクスポート。',
        'pm.tab.gate': 'リリース判定ゲート',
        'pm.tab.notes': '自動リリースノート',
        'pm.tab.radar': 'リスク & ドリフトレーダー',
        'pm.tab.exports': 'Office エクスポートハブ',
        'pm.gate.evaluate': 'ゲート評価',
        'pm.gate.releaseTag': 'リリースタグ',
        'pm.gate.prevReleaseTag': '前回リリースタグ',
        'pm.gate.score': '準備スコア',
        'pm.gate.verdict.go': 'GO (承認)',
        'pm.gate.verdict.goWaivers': 'GO ({count} 件のウェイバー付)',
        'pm.gate.verdict.conditional': '条件付き GO',
        'pm.gate.verdict.noGo': 'NO-GO (保留)',
        'pm.gate.trendVsPrev': '{tag} 比',
        'pm.gate.uatSegmented': '優先度別 UAT 進捗 (P0–P3)',
        'pm.gate.blockedPct': 'ブロック率',
        'pm.gate.qcSignoff': '社内 QC サインオフ',
        'pm.gate.clientSignoff': '顧客 UAT サインオフ',
        'pm.gate.pending': '承認待ち',
        'pm.gate.signedBy': '署名者',
        'pm.gate.blockers': 'リリースブロッカー',
        'pm.gate.noBlockers': 'リリースブロッカーはありません。',
        'pm.gate.waivers': '適用中のウェイバー',
        'pm.gate.noWaivers': 'このリリースに有効なウェイバーはありません。',
        'pm.gate.createWaiver': 'ウェイバー作成',
        'pm.gate.waived': '免除済み',
        'pm.gate.breakdown': 'スコア内訳',
        'pm.waiver.modalTitle': 'ガバナンス付きウェイバー作成',
        'pm.waiver.blockerKey': 'ブロッカーキー',
        'pm.waiver.reason': '免除理由',
        'pm.waiver.mitigation': '緩和計画',
        'pm.waiver.expiresAt': '有効期限',
        'pm.waiver.dualNotice': 'Critical ブロッカーには別の Tech Lead または Admin による二重署名が必要です。',
        'pm.waiver.coApprover': '共同承認者ユーザー名 (Tech Lead / Admin)',
        'pm.waiver.coNotes': '共同承認コメント',
        'pm.waiver.submit': '承認してウェイバーを登録',
        'pm.notes.title': '自動リリースノート & 顧客向けサマリー',
        'pm.notes.generate': 'リリースノート生成',
        'pm.notes.generating': '生成中...',
        'pm.notes.saveAsDoc': 'ドキュメント版として保存 (doc_role: release_notes)',
        'pm.notes.docKey': 'ドキュメントキー (任意)',
        'pm.notes.tabTechnical': '技術リリースノート',
        'pm.notes.tabClient': '顧客向けサマリー (client_visible)',
        'pm.notes.feedbackTitle': 'AI 出力フィードバック & 帰属情報',
        'pm.radar.title': 'リスク & コントラクトドリフトレーダー',
        'pm.radar.staleDocs': '古いドキュメント',
        'pm.radar.driftedContracts': 'ドリフトしたコントラクト',
        'pm.radar.untestedP0': '未テストの P0 要件',
        'pm.radar.openCriticalRcas': '未解決の Critical RCA',
        'pm.radar.needsRevalidation': '再検証が必要な M8 ルール',
        'pm.radar.staleTranslations': '古い翻訳',
        'pm.radar.outdatedFeedback': 'ドキュメント陳腐化フィードバック',
        'pm.exports.title': 'プロジェクト隔離 Office エクスポートハブ',
        'pm.exports.generateBtn': 'エクスポート生成',
        'pm.exports.generating': 'エクスポート中...',
        'pm.exports.docx': 'アーキテクチャ仕様書 (.docx)',
        'pm.exports.xlsx': 'トレーサビリティマトリクス (.xlsx)',
        'pm.exports.pptx': 'エグゼクティブ資料 (.pptx)',
        'pm.exports.wiki': 'Wiki Markdown (.md)',
        'pm.exports.availableFiles': '生成済みエクスポートファイル',
        'pm.exports.noFiles': 'このプロジェクトのエクスポートはまだありません。',
        'pm.portalRestricted': 'PM リリースハブは社内プロジェクトメンバー専用です。',

        // Client / Executive Portal (M7)
        'portal.title': 'クライアント & エグゼクティブポータル',
        'portal.subtitle': '承認済みドキュメント、UAT 進捗、リリースサマリー、ZIP パック、および顧客 UAT サインオフ。',
        'portal.nav.overview': 'リリース状況 & UAT',
        'portal.nav.docs': '承認済みドキュメント',
        'portal.nav.notes': 'リリースノート',
        'portal.nav.signoff': 'UAT サインオフ',
        'portal.health.title': 'エグゼクティブ リリース状況',
        'portal.health.uatProgress': 'UAT 検証進捗',
        'portal.health.overallPass': '全体合格率',
        'portal.health.approvedDocsCount': '承認済みドキュメント',
        'portal.health.signoffReadyCount': 'サインオフ待ちサイクル',
        'portal.health.downloadPack': 'リリースパック (.zip) ダウンロード',
        'portal.health.downloadingPack': 'パックを準備中...',
        'portal.docs.title': '承認済み成果物',
        'portal.docs.searchPlaceholder': '承認済みドキュメントを検索...',
        'portal.docs.selectPrompt': '左の一覧から承認済みドキュメントを選択して閲覧、ダウンロード、またはコメントを投稿してください。',
        'portal.docs.downloadMd': 'Markdown (.md) ダウンロード',
        'portal.docs.downloadDocx': 'Word (.docx) ダウンロード',
        'portal.docs.approvedBadge': '承認済み',
        'portal.docs.empty': 'このプロジェクトで公開されている承認済みドキュメントはまだありません。',
        'portal.comments.title': 'クライアントコメント',
        'portal.comments.visibilityNotice': '顧客およびデリバリーチームに共有 (client_visible)',
        'portal.comments.placeholder': '質問や確認事項を入力してください (最大 4,000 文字)...',
        'portal.comments.post': 'コメントを投稿',
        'portal.comments.empty': 'このバージョンのコメントはまだありません。',
        'portal.notes.title': '顧客向けリリースサマリー',
        'portal.notes.empty': '公開されているリリースサマリーはまだありません。',
        'portal.signoff.title': '顧客 UAT 受入サインオフ',
        'portal.signoff.subtitle': '完了した UAT サイクルを確認し、正式な受入判定を送信します。',
        'portal.signoff.approve': '承認 (Approve)',
        'portal.signoff.conditional': '条件付き承認 (Conditional)',
        'portal.signoff.reject': '却下 (Reject)',
        'portal.signoff.notesPlaceholder': 'サインオフの備考や条件 (最大 2,000 文字)...',
        'portal.signoff.submit': 'サインオフを送信',
        'portal.signoff.locked': '署名済み・ロック済み',
        'portal.signoff.lockedHint': '送信後の顧客サインオフは変更できません。再署名には新しいサイクルの複製が必要です。',
        'portal.signoff.notReady': '社内 QC のサインオフ準備完了を待っています。',
        'portal.signoff.empty': 'このプロジェクトに利用可能な UAT サイクルがまだありません。',
        'portal.feedback.title': '問題報告・改善フィードバック',
        'portal.feedback.hint': 'ドキュメントやサマリーに誤りを見つけた場合は、レビュー用のフィードバックを送信できます。',

        // DMS, BA, QC, Learning labels
        'dms.title': 'ドキュメントハブ',
        'dms.status.active': '有効',
        'dms.status.draft': '下書き',
        'dms.status.in_review': 'レビュー中',
        'dms.status.approved': '承認済み',
        'dms.status.archived': 'アーカイブ済み',
        'dms.action.approve': '承認',
        'dms.action.requestChanges': '修正依頼',
        'dms.action.publish': '公開',
        'dms.action.rollback': 'ロールバック',
        'ba.title': 'BA ワークスペース & RTM',
        'ba.requirements': '要件レジストリ',
        'ba.rtm': 'トレーサビリティマトリクス (RTM)',
        'ba.specStudio': 'Spec Studio Copilot',
        'ba.reanchor': 'リンク再アンカー',
        'qc.title': 'QC ワークベンチ & UAT',
        'qc.workbench': 'QC ワークベンチ',
        'qc.uatCycles': 'UAT サイクル',
        'qc.rcaTriage': 'RCA トリアージボード',
        'qc.diffToTests': 'Diff からテスト生成',
        'learning.title': 'AI フィードバック & 学習ハブ',
        'learning.reviewQueue': 'レビューキュー',
        'learning.rulesRegistry': '学習ルール台帳',
        'learning.attributionLedger': '帰属・説明責任台帳',
        'learning.reportIssue': '誤りの報告・フィードバック',

        // Shell, Topbar & Home (UX-SHELL-NAV)
        'shell.searchPlaceholder': 'ドキュメント・コード・機能を検索...',
        'shell.quickConnect': 'CodeVista 接続',
        'shell.quickGateway': 'AI Gateway · Mac Mini',
        'shell.newProject': '新規',
        'shell.moreNav': '詳細ツールを表示',
        'shell.previewRole': 'ロール別プレビュー',
        'shell.profileKeys': 'アカウント & API キー',
        'shell.quickGuide': 'クイックガイド',
        'shell.signOut': 'ログアウト',
        'shell.contextLabel': 'ソース・ブランチ・ドキュメント範囲',
        'shell.source': 'ソース',
        'shell.branch': 'ブランチ',
        'shell.legacyOverviewSummary': 'システム技術情報 (CLI・ハードウェア・Memory Sectors)',
        'shell.toggleSidebar': 'サイドバーを切り替え',
        'shell.themeToggle': 'カラーテーマ切り替え',
        'shell.notifications': '通知',
        'shell.selectedProject': '選択中のプロジェクト',

        // Quality Assurance, Compare, Translation Studio & Template Hub
        'nav.section.quality_assurance': '品質保証 & ツール',
        'nav.btnTabQcCompare': 'テストケース比較',
        'nav.btnTabTranslate': '翻訳スタジオ',
        'nav.btnTabTemplates': 'テンプレートハブ',
        'role.qc': '品質保証 (QC / Tester)',
        'role.qcShort': 'QC / Tester',
        'qc.compare': 'テストケース比較',
        'translate.title': '翻訳スタジオ',
        'templates.title': 'テンプレートハブ'
    }
};

let currentLocale = 'vi';
let manualLocaleOverride = false;
const localeListeners = new Set();

export function normalizeLocale(rawLocale) {
    const code = String(rawLocale || '').trim().toLowerCase().split(/[-_]/)[0];
    return VALID_LOCALE_CODES.has(code) ? code : 'vi';
}

function readStoredLocale() {
    try {
        if (typeof localStorage === 'undefined') return '';
        const stored = localStorage.getItem(LOCALE_STORAGE_KEY);
        return stored ? normalizeLocale(stored) : '';
    } catch (_) {
        return '';
    }
}

function writeStoredLocale(locale) {
    try {
        if (typeof localStorage !== 'undefined') {
            localStorage.setItem(LOCALE_STORAGE_KEY, locale);
        }
    } catch (_) {
        // Ignore storage quota/security errors
    }
}

export function extractLocaleFromAccount(account) {
    if (!account || typeof account !== 'object') return '';
    let prefs = account.ui_preferences_json ?? account.ui_preferences ?? null;
    if (typeof prefs === 'string' && prefs.trim()) {
        try {
            prefs = JSON.parse(prefs);
        } catch (_) {
            prefs = null;
        }
    }
    if (prefs && typeof prefs === 'object' && prefs.locale) {
        return normalizeLocale(prefs.locale);
    }
    return '';
}

function applyDocumentLang(locale) {
    if (typeof document !== 'undefined' && document.documentElement) {
        document.documentElement.lang = locale;
    }
}

export function syncLocaleFromAccount(account = null, { force = false } = {}) {
    if (!manualLocaleOverride) {
        const stored = readStoredLocale();
        if (stored) {
            const changed = currentLocale !== stored;
            currentLocale = stored;
            applyDocumentLang(currentLocale);
            if (changed) notifyLocaleChanged();
            return currentLocale;
        }
    }
    const resolvedAccount = account || PBWorkbench.getAccount();
    const acctLocale = extractLocaleFromAccount(resolvedAccount);
    if (acctLocale && (force || !manualLocaleOverride)) {
        const changed = currentLocale !== acctLocale;
        currentLocale = acctLocale;
        applyDocumentLang(currentLocale);
        if (changed) notifyLocaleChanged();
        return currentLocale;
    }
    applyDocumentLang(currentLocale);
    return currentLocale;
}

function notifyLocaleChanged() {
    applyDocumentLang(currentLocale);
    if (typeof window !== 'undefined' && typeof window.dispatchEvent === 'function' && typeof CustomEvent === 'function') {
        try {
            window.dispatchEvent(new CustomEvent('pb:locale-changed', { detail: { locale: currentLocale } }));
        } catch (_) {
            // Ignore CustomEvent dispatch issues in non-browser runtimes
        }
    }
    localeListeners.forEach((fn) => {
        try {
            fn(currentLocale);
        } catch (err) {
            console.warn('PBI18n locale listener error:', err);
        }
    });
}

export function getLocale() {
    if (!manualLocaleOverride) {
        const stored = readStoredLocale();
        if (stored) return stored;
        const acctLocale = extractLocaleFromAccount(PBWorkbench.getAccount());
        if (acctLocale) return acctLocale;
    }
    return currentLocale;
}

export function setLocale(lang) {
    const next = normalizeLocale(lang);
    manualLocaleOverride = true;
    const changed = currentLocale !== next;
    currentLocale = next;
    writeStoredLocale(next);
    applyDocumentLang(next);
    if (changed) {
        notifyLocaleChanged();
    } else if (typeof window !== 'undefined' && typeof window.dispatchEvent === 'function' && typeof CustomEvent === 'function') {
        try {
            window.dispatchEvent(new CustomEvent('pb:locale-changed', { detail: { locale: next } }));
        } catch (_) {
            // Ignore
        }
    }
    return currentLocale;
}

export function subscribeLocale(fn) {
    if (typeof fn !== 'function') return () => {};
    localeListeners.add(fn);
    return () => {
        localeListeners.delete(fn);
    };
}

function interpolate(template, vars) {
    if (!vars || typeof vars !== 'object') return template;
    return String(template).replace(/\{([a-zA-Z0-9_]+)\}/g, (match, token) => {
        if (Object.prototype.hasOwnProperty.call(vars, token) && vars[token] !== undefined && vars[token] !== null) {
            return String(vars[token]);
        }
        return match;
    });
}

/**
 * Translate `key` using the active locale, falling back to English, then `fallback`.
 * Supports `t(key, fallback)` as well as `t(key, varsObj, fallback)`.
 */
export function t(key, varsOrFallback = '', maybeFallback = '') {
    const locale = getLocale();
    let vars = null;
    let fallback = '';
    if (typeof varsOrFallback === 'object' && varsOrFallback !== null) {
        vars = varsOrFallback;
        fallback = typeof maybeFallback === 'string' ? maybeFallback : '';
    } else {
        fallback = typeof varsOrFallback === 'string' ? varsOrFallback : '';
    }

    const dict = DICTIONARY[locale] || DICTIONARY.en;
    const raw = (dict && dict[key]) || (DICTIONARY.en && DICTIONARY.en[key]) || fallback || key;
    return interpolate(raw, vars);
}

export function renderLocaleSwitcherHtml({ id = 'pbLocaleSelect', current = null, className = '' } = {}) {
    const esc = PBWorkbench.escapeHTML;
    const active = normalizeLocale(current || getLocale());
    const options = SUPPORTED_LOCALES.map(loc => {
        const sel = loc.code === active ? ' selected' : '';
        return `<option value="${esc(loc.code)}"${sel}>${esc(loc.flag)} · ${esc(loc.nativeLabel)}</option>`;
    }).join('');
    return `
        <label class="pb-i18n-switcher ${esc(className)}" style="display:inline-flex;align-items:center;gap:0.35rem;font-size:0.78rem;color:var(--text-muted);">
            <i class="fa-solid fa-language" aria-hidden="true" style="color:var(--brand);"></i>
            <span class="sr-only">${esc(t('common.language', 'Language'))}</span>
            <select id="${esc(id)}" data-pb-locale-select aria-label="${esc(t('common.language', 'Language'))}"
                style="padding:0.28rem 0.55rem;border-radius:var(--radius-sm);border:1px solid var(--border-subtle);background:var(--bg-surface);color:var(--text-primary);font-size:0.78rem;font-weight:600;">
                ${options}
            </select>
        </label>
    `;
}

// Initialize locale from current account/storage and keep synced on account updates
syncLocaleFromAccount(PBWorkbench.getAccount());
PBWorkbench.subscribeAccount((account) => {
    syncLocaleFromAccount(account);
});

const PBI18n = {
    SUPPORTED_LOCALES,
    DICTIONARY,
    normalizeLocale,
    getLocale,
    setLocale,
    subscribeLocale,
    syncLocaleFromAccount,
    extractLocaleFromAccount,
    t,
    renderLocaleSwitcherHtml
};

if (typeof window !== 'undefined') {
    window.PBI18n = PBI18n;
}
if (typeof globalThis !== 'undefined') {
    globalThis.PBI18n = PBI18n;
}

export default PBI18n;
