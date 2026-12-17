# Danh sách Tác vụ Triển khai Chi tiết (`tasks/todo.md`): Project-Brain `v3.1.0`

> **Canonical Plan**: [`docs/plans/doc-versioning-and-stakeholder-suite.plan.md`](file:///Users/macbbook/SourceCodes/Project-Brain/docs/plans/doc-versioning-and-stakeholder-suite.plan.md)  
> **Executive Plan**: [`tasks/plan.md`](file:///Users/macbbook/SourceCodes/Project-Brain/tasks/plan.md)  
> **Approved Spec**: [`docs/specs/doc-versioning-and-stakeholder-suite.spec.md`](file:///Users/macbbook/SourceCodes/Project-Brain/docs/specs/doc-versioning-and-stakeholder-suite.spec.md)  
> **Tổng phạm vi**: `24` Tasks (`TASK-V31-01` .. `TASK-V31-24`) · `5` Checkpoints (`CP-1` .. `CP-5`) · `35/35` ACs · `0` file overlap trong mọi `parallel_group`.

---

# WAVE 1: Enterprise DMS v2 Core, Governance & Document Hub UI (`M1`, `M2`, `M3`)

## Task `TASK-V31-01`: Migration `014` & Nền tảng Multi-Tenant 3 Tầng (`SEQ-DB`)

- **Parallel Group**: `None (Sequential Root)` · **Channel (`HYBRID_60_DESKTOP`)**: `Channel A (gemini-desktop-app)` / fallback `gemini-4-neon (high)`
- **Description:** Khởi tạo schema `014` chuẩn ANSI SQLite/PostgreSQL cho toàn bộ 3 bảng Master (`project_governance_policies`, `account_persona_profiles`, `document_templates`) và 15 bảng Project-Root mới, đồng bộ `_TENANT_COMMON_STATEMENTS` & `_ROOT_ONLY_STATEMENTS` trong `tenant_manager.py`, phân luồng chuẩn `_MASTER_ONLY_TABLES`/`_PROJECT_ROOT_TABLES` (gỡ `v3_rca_incidents` khỏi `_PROJECT_NO_BRANCH_TABLES` & `_TENANT_COMMON_STATEMENTS`), nâng cấp `translate_query()` quote-aware, sửa PG overlay view (`source_id` + thứ tự cột sau `resolved_tier`), tách `analyze_cross_source_impact()`, và thêm `defusedxml` vào `pyproject.toml`.
- **Acceptance criteria:**
  - [x] Migration `014_doc_versioning_v2_and_stakeholders.sql` chạy sạch trên cả SQLite và kiểm tra cú pháp ANSI PG (không `$$`, không `ALTER IF NOT EXISTS`, không `INSERT OR REPLACE`).
  - [x] `_ensure_doc_v2_columns_on_conn` & `_ensure_v2_project_root_tables_on_conn` nâng cấp idempotent DB `v3.0` lên `UNIQUE(project_id, source_id, branch, doc_key, version)` cho phép cùng `(doc_key, version)` tồn tại ở `__default__` và `__shared__` không xung đột (`AC-DMS-02`, `AC-DMS-04`, `AC-DMS-08`, `AC-QC-04`, `AC-LEARN-05`).
  - [x] `_create_pg_views_for_branch()` đặt cột mới sau `resolved_tier` và thêm `AND b.source_id = r.source_id`; `translate_query()` không đổi `?` nằm trong literal string; `tenant_manager.analyze_cross_source_impact()` hoạt động độc lập (`AC-BA-04`).
- **Verification:**
  - [x] Tests pass: `pytest tests/test_migration_014_multidb.py tests/test_multi_db_and_branch_schema.py tests/test_project_sources_isolation.py -v`
  - [x] Build/Install check: `python -c "import defusedxml, projectbrain.core.db, projectbrain.core.tenant_manager"`
  - [x] Manual check: Xác nhận không có câu lệnh SQL `JOIN` giữa `_MASTER_ONLY_TABLES` và `_PROJECT_ROOT_TABLES`.
- **Dependencies:** `None`
- **Files likely touched (`4` src + `1` test):**
  - `src/projectbrain/migrations/014_doc_versioning_v2_and_stakeholders.sql` [NEW]
  - `src/projectbrain/core/db.py` [MOD]
  - `src/projectbrain/core/tenant_manager.py` [MOD]
  - `pyproject.toml` [MOD]
  - `tests/test_migration_014_multidb.py` [NEW]
- **Estimated scope:** `Medium (4 source files, 1 test file)`

---

## Task `TASK-V31-02`: Khóa Hợp đồng Giao thức Không chu trình & Security Guards (`SEQ-CTR`)

- **Parallel Group**: `None (Sequential Contract Lock)` · **Channel (`HYBRID_60_DESKTOP`)**: `Channel A (gemini-desktop-app)` / fallback `gemini-4-neon (high)`
- **Description:** Khóa trước 3 giao thức lõi (`AuditHook`, `LearnedRulesProvider`, `UATStatusProvider`) cùng registry singleton tại `v31_contracts.py`, mở rộng `plugins/base.py` thêm `PluginCategory.TRACKER_BRIDGE` & `TrackerBridgePlugin` ABC, và xây dựng bộ hàm phòng thủ biên tại `server/security_guards.py` (regex `doc_key`/`version`, magic-byte/ZIP-bomb/`defusedxml`, per-project path jail, `_validate_outbound_url()` chống SSRF/IMDS, HMAC-SHA256 300s + nonce cache, mã hóa secret, trung hòa formula `.xlsx`, rate limiter).
- **Acceptance criteria:**
  - [x] `v31_contracts.py` xuất đủ `AuditHook`, `LearnedRulesProvider`, `UATStatusProvider` + register/get helpers với fallback an toàn khi module chưa nạp.
  - [x] `plugins/base.py` định nghĩa `PluginCategory.TRACKER_BRIDGE` và `TrackerBridgePlugin` ABC không làm vỡ `test_plugin_kernel.py` (`AC-PM-04`).
  - [x] `security_guards.py` chặn đúng `doc_key`/`version` sai regex, magic bytes giả, ZIP bomb (>100 MB hoặc >20:1), symlink/traversal ngoài path jail, Private IP/IMDS `169.254.169.254`, HMAC quá 300s/trùng nonce, và escape `'` cho ô `.xlsx` bắt đầu bằng `=`, `+`, `-`, `@`, `\t`, `\r` (`AC-SEC-04`, `AC-SEC-05`).
- **Verification:**
  - [x] Tests pass: `pytest tests/test_v31_contracts_and_guards.py tests/test_plugin_kernel.py -v`
  - [x] Manual check: Import `v31_contracts`, `plugins.base`, `server.security_guards` không gây circular import.
- **Dependencies:** `TASK-V31-01`
- **Files likely touched (`3` src + `1` test):**
  - `src/projectbrain/graphify_engine/v31_contracts.py` [NEW]
  - `src/projectbrain/plugins/base.py` [MOD]
  - `src/projectbrain/server/security_guards.py` [NEW]
  - `tests/test_v31_contracts_and_guards.py` [NEW]
- **Estimated scope:** `Medium (3 source files, 1 test file)`

---

## Task `TASK-V31-03`: Lõi Quản lý Phiên bản Tài liệu v2 — `M1 Core Engine` (`WAVE1-ENGINES`)

- **Parallel Group**: `WAVE1-ENGINES` *(Disjoint with `T04`, `T05`)* · **Channel (`HYBRID_60_DESKTOP`)**: `Channel A (gemini-desktop-app — 1/1 in group)` / fallback `gemini-4-neon (high)`
- **Description:** Nâng cấp `doc_versioning.py` với ANSI `ON CONFLICT`, lọc cứng `source_id`, đọc `/content` phân trang, tải `/download` (original/md/docx kèm cover page + revision table trong `asyncio.to_thread()`), `/diff` nâng cao (metadata-only mặc định, unified diff chéo branch/source, `provider_used`/`fallback_reason`), non-destructive `rollback` (`0 OCR`, smart vector reuse, duyệt branch lineage), version immutability & optimistic lock (`409`), `upload-batch`, `search-history`, `restore`, `resolution_mode`, `promote_branch_documents()` (pre-drop + `dry_run` + compensating rollback), và phát sự kiện staleness cho `LearnedRulesProvider`.
- **Acceptance criteria:**
  - [x] `/content` phân trang đúng `unit_offset`/`unit_limit`; DOCX download tạo cover page + revision table và lưu blob trong path jail (`AC-DMS-01`).
  - [x] `/diff` lọc theo `source_id`, hỗ trợ chéo branch/source, metadata-only khi `include_content=false` (`AC-DMS-02`).
  - [x] `rollback` từ `v2` về `v1` sinh `v3` với `ocr_calls == 0`, tái sử dụng vectors còn tồn tại, tôn trọng `activate=false`/`require_doc_approval`, ghi `AuditHook` (`AC-DMS-03`); trùng version hoặc sai `expected_parent_version`/`expected_state` trả `409` (`AC-DMS-04`).
  - [x] `promote_branch_documents()` hỗ trợ `dry_run=true`, hoàn tác được khi graph fail (`AC-DMS-07`), `upload-batch`/`search-history`/`is_translation_stale`/`resolution_mode` chạy đúng (`AC-DMS-08`), và gọi `handle_document_mutated()` khi đổi phiên bản (`AC-LEARN-03`).
- **Verification:**
  - [x] Tests pass: `pytest tests/test_doc_versioning_v2.py tests/test_branch_delta_and_doc_versioning.py -v`
  - [x] Manual check: Xác nhận đã thay toàn bộ `INSERT OR REPLACE INTO document_versions` bằng ANSI `ON CONFLICT`.
- **Dependencies:** `TASK-V31-02`
- **Files likely touched (`1` src + `1` test):**
  - `src/projectbrain/graphify_engine/doc_versioning.py` [MOD]
  - `tests/test_doc_versioning_v2.py` [NEW]
- **Estimated scope:** `Medium (1 source file, 1 test file)`

---

## Task `TASK-V31-04`: Lõi Quản trị Phê duyệt, Baselines & Kiểm toán Nối băm — `M2 Governance Engine` (`WAVE1-ENGINES`)

- **Parallel Group**: `WAVE1-ENGINES` *(Disjoint with `T03`, `T05`)* · **Channel (`HYBRID_60_DESKTOP`)**: `Channel B (gemini-4-hydrogen, high)`
- **Description:** Xây dựng `doc_governance.py` cài đặt bảng ánh xạ vòng đời `(status, approval_status)` (cô lập tuyệt đối `draft`/`in_review`/`approved` khỏi RAG & GraphStore), quản trị `project_governance_policies` theo Q1 kèm Backward Compatibility Guard, `document_reviews` (chặn self-approval), `document_comments` (`internal` vs `client_visible` + xác thực `parent_comment_id`), `document_baselines` + `freeze` (`409` chặn archive) + CR `compare`, `HashChainedAuditService(AuditHook)` nối băm `governance_audit_logs`, `document_templates` (Master DB + seed 8+ mẫu), và `get_notifications_feed()`.
- **Acceptance criteria:**
  - [x] Bản ghi `draft`/`in_review`/`approved` không bao giờ ghi vào RAG/GraphStore cho tới khi `publish` (`approved -> active`); `document_comments` lọc cứng `visibility` (`AC-DMS-05`).
  - [x] `freeze` baseline khóa bất biến (`409` khi sửa/archive bản ghi đang ghim) và `compare` sinh đầy đủ CR Delta Report (`AC-DMS-06`, `AC-DMS-04`).
  - [x] `prevent_self_approval=true` chặn `actor.username == doc.created_by_username` (`403`); `verify_audit_chain(project_id)` trả `True` khi toàn vẹn và `False` khi bị sửa lén (`AC-SEC-03`).
  - [x] `document_templates` lưu tại Master DB hỗ trợ `project_id='__global__'` với >= 8 mẫu chuẩn (`AC-BA-03`).
- **Verification:**
  - [x] Tests pass: `pytest tests/test_doc_governance.py -v`
  - [x] Manual check: Xác nhận `project_governance_policies` hoạt động đúng Q1 Backward Compatibility Guard khi không có auth/env.
- **Dependencies:** `TASK-V31-02`
- **Files likely touched (`1` src + `1` test):**
  - `src/projectbrain/graphify_engine/doc_governance.py` [NEW]
  - `tests/test_doc_governance.py` [NEW]
- **Estimated scope:** `Medium (1 source file, 1 test file)`

---

## Task `TASK-V31-05`: Hook Promote Graph, KB Linker Single-Fetch & Xuất `.xlsx` An toàn (`WAVE1-ENGINES`)

- **Parallel Group**: `WAVE1-ENGINES` *(Disjoint with `T03`, `T04`)* · **Channel (`HYBRID_60_DESKTOP`)**: `Channel B (gemini-4-hydrogen, medium)`
- **Description:** Cập nhật `graphify_engine/store.py` bổ sung hợp đồng `pre_drop_callback` & `rollback_callback` phối hợp pre-drop document promotion & đảm bảo ngoại lệ rõ ràng cho compensating rollback, nâng cấp `graphify_engine/kb_linker.py` cho phép `trace_code_and_docs()` nhận `store` nạp sẵn + `source_id`, và cập nhật `graphify_engine/doc_synthesizer.py` áp dụng `sanitize_spreadsheet_cell()` cho mọi xuất `.xlsx`.
- **Acceptance criteria:**
  - [x] `tests/test_branch_doc_promotion.py` kiểm thử đơn vị hợp đồng `pre_drop_callback` (chạy trước khi xóa overlay schema) & `rollback_callback` (gọi khi graph promote lỗi) của `GraphStore` bằng **stub/mock callback** (**0 import từ `doc_versioning.py`** để đảm bảo `T05` chạy song song độc lập với `T03`); tích hợp thực `AC-DMS-07` với `promote_branch_documents()` (`T03`) được kiểm chứng tại `TASK-V31-07` (`tests/test_dms_routes.py`).
  - [x] `UnifiedKBBuilder.trace_code_and_docs(store=..., source_id=...)` tái sử dụng subgraph đã nạp đúng 1 lần và lọc chuẩn `source_id` (`AC-BA-04`).
  - [x] `doc_synthesizer.py` chèn `'` trước mọi ô `.xlsx` bắt đầu bằng `=`, `+`, `-`, `@`, `\t`, `\r` (`AC-SEC-04`).
- **Verification:**
  - [x] Tests pass: `pytest tests/test_branch_doc_promotion.py tests/test_doc_synthesizer.py tests/test_kb_linker.py tests/test_graphify_store.py -v`
- **Dependencies:** `TASK-V31-02`
- **Files likely touched (`3` src + `1` test):**
  - `src/projectbrain/graphify_engine/store.py` [MOD]
  - `src/projectbrain/graphify_engine/kb_linker.py` [MOD]
  - `src/projectbrain/graphify_engine/doc_synthesizer.py` [MOD]
  - `tests/test_branch_doc_promotion.py` [NEW]
- **Estimated scope:** `Medium (3 source files, 1 test file)`

---

## Checkpoint `CP-1`: Sau Tasks `TASK-V31-01` .. `TASK-V31-05` (Foundation & Wave 1 Engines)
- [x] `pytest tests/test_migration_014_multidb.py tests/test_v31_contracts_and_guards.py tests/test_doc_versioning_v2.py tests/test_doc_governance.py tests/test_branch_doc_promotion.py -v` xanh 100%
- [x] Toàn bộ **228+ baseline tests** xanh (`pytest --ignore=tests/test_live_project_kb.py -q`)
- [x] Xác nhận DDL `014` chuẩn ANSI SQLite/PG và không có hồi quy Q1 trên các bài test không auth

---

## Task `TASK-V31-06`: Middleware Bảo mật, Persona IAM & Cổng Router v3.1 (`SEQ-SEC-IAM`)

- **Parallel Group**: `None (Sequential Wave 1 Security & Router Gate)` · **Channel (`HYBRID_60_DESKTOP`)**: `Channel B (gemini-4-carbon, high — Rule 1 Security Locked)`
- **Description:** Gia cố `server/api.py` và `server/routes/auth.py`: thu hẹp miễn trừ Swagger `/docs/` thành đúng 4 path, bảo vệ `/dms`, `/ba`, `/qa`, `/portal`, `/learning`, `/notifications`, áp dụng default-deny `portal:only` trên REST & MCP (gỡ `/kb/exports/*`, chỉ mở 3 POST trong `_CLIENT_ALLOWED_WRITE_PATTERNS`), ánh xạ Q4 (`reader` chưa có profile → `client` `portal:only`), bổ sung `PUT /auth/personas/{username}`, `POST /auth/me/active-persona` (vào `is_self_service_auth_route`), cascade-delete persona, seed-token guard, `_require_capability`, MCP `ContextVar` + 16 `_WRITE_TOOL_KEYWORDS`, `HttpOnly; SameSite=Lax` cookie, CSP/security headers, `PB_CORS_ORIGINS`, và `_include_optional_v31_routers(app)` nạp động 5 router v3.1.
- **Acceptance criteria:**
  - [x] `/dms/*`, `/ba/*`, `/qa/*`, `/portal/*`, `/learning/*` trả `401` khi bật `PB_REQUIRE_REST_AUTH=true` không token; Swagger chỉ miễn trừ 4 path chuẩn (`AC-SEC-01`).
  - [x] Tài khoản `client` (`portal:only`, kể cả `reader` cũ chưa có profile theo Q4) bị chặn `403` trên `/kb/exports/*`, `/plugins/*`, `/audit`, `/impact`, `/learning/rules/*/rate`, `/mcp` write/internal và chỉ gọi được GET allowlist + 3 POST whitelist (`AC-SEC-01`, `AC-ROLE-01`).
  - [x] `POST /auth/me/active-persona` từ chối persona ngoài `allowed_personas_json`; `PUT /auth/personas/{u}` chặn non-admin `403`; seed token bị chặn `403` khi ký duyệt/signoff/waive; `pb_pat_*` tuân `role_scope` (`AC-SEC-02`, `AC-SEC-03`, `AC-ROLE-02`).
  - [x] Đăng nhập trả cookie `HttpOnly; SameSite=Lax`; phản hồi có CSP, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY` (`AC-SEC-06`).
- **Verification:**
  - [x] Tests pass: `pytest tests/test_security_iam_v31.py tests/test_full_auth_system.py tests/test_mcp_auth.py -v`
- **Dependencies:** `CP-1` (`TASK-V31-03`, `TASK-V31-04`, `TASK-V31-05`)
- **Files likely touched (`2` src + `1` test):**
  - `src/projectbrain/server/api.py` [MOD]
  - `src/projectbrain/server/routes/auth.py` [MOD]
  - `tests/test_security_iam_v31.py` [NEW]
- **Estimated scope:** `Medium (2 source files, 1 test file)`

---

## Task `TASK-V31-07`: Tuyến đường REST DMS v2, Governance & Pre-Drop Promote (`WAVE1-API-UI`)

- **Parallel Group**: `WAVE1-API-UI` *(Disjoint with `T08`)* · **Channel (`HYBRID_60_DESKTOP`)**: `Channel A (gemini-desktop-app — 1/1 in group)` / fallback `gemini-4-hydrogen (high)`
- **Description:** Mở rộng `server/routes/sources.py` (sửa `parse_tenant_spec`/`source_id`, `/content`, `/download`, `/rollback`, `/upload-batch`, `/search-history`, `PATCH`/`DELETE`/`restore`), tạo mới `server/routes/docs_governance.py` (`transition`, `comments`, `audit`, `/dms/baselines/*`, `/dms/templates`, `/dms/governance-policy`, `/notifications/feed`), và cập nhật `server/routes/graphify.py` (`PromoteRequest` gọi `promote_branch_documents()` trước khi drop overlay graph + compensating rollback), sử dụng `_require_capability()` & `_include_optional_v31_routers()` từ `TASK-V31-06`.
- **Acceptance criteria:**
  - [x] Toàn bộ 17 nhóm endpoint DMS & Governance tại Spec Mục 4.3.A hoạt động đúng HTTP status (`200`/`400`/`403`/`409`), kiểm tra `project_id` + `WHERE id = ? AND project_id = ?`, và trả header download an toàn (`AC-DMS-01` .. `AC-DMS-08`).
  - [x] `POST /graphify/promote` hỗ trợ `source_id`, `include_documents=True`, `dry_run=False`, chạy thực `promote_branch_documents()` (`T03`) trước `GraphStore.promote_branch_to_root()` (`T05`) kèm compensating rollback — kiểm chứng tích hợp đầy đủ `AC-DMS-07` trong `tests/test_dms_routes.py`.
  - [x] Endpoint `GET/PUT /dms/governance-policy` quản trị chính sách phê duyệt Q1 (chỉ `pm`/`admin` được `PUT`).
- **Verification:**
  - [x] Tests pass: `pytest tests/test_dms_routes.py tests/test_graphify_integration.py -v`
- **Dependencies:** `TASK-V31-06`
- **Files likely touched (`3` src + `1` test):**
  - `src/projectbrain/server/routes/sources.py` [MOD]
  - `src/projectbrain/server/routes/docs_governance.py` [NEW]
  - `src/projectbrain/server/routes/graphify.py` [MOD]
  - `tests/test_dms_routes.py` [NEW]
- **Estimated scope:** `Medium (3 source files, 1 test file)`

---

## Task `TASK-V31-08`: Cầu nối SPA ES Modules, DOMPurify & Persona Switcher (`WAVE1-API-UI`)

- **Parallel Group**: `WAVE1-API-UI` *(Disjoint with `T07`)* · **Channel (`HYBRID_60_DESKTOP`)**: `Channel B (gemini-4-neon, medium — 5 files)`
- **Description:** Vendor `dompurify.min.js`, xây dựng `modules/workbench_bridge.js` (`window.PBWorkbench`) và `modules/persona_nav.js` (Persona Switcher + chuông thông báo), chuyển `index.html` sang `<script type="module" src="/static/app.js">`, nâng cấp `app.js` mở rộng `registerRoutes`/`normalizePathname` và chuyển fetch sang `credentials: 'same-origin'` (`HttpOnly` cookie từ `TASK-V31-06`, bỏ `?token=` & `localStorage` token).
- **Acceptance criteria:**
  - [x] `window.PBWorkbench` cung cấp đủ `apiFetch`, `getContext`/`subscribeContext`, `getAccount`/`hasCapability`, `showToast`, `confirmAction`, `escapeHTML`, `renderSafeMarkdown` (DOMPurify chặn `<script>` và `javascript:`/`data:` URLs), `registerRoutes` (`AC-DMS-09`, `AC-SEC-06`).
  - [x] `persona_nav.js` chỉ hiển thị persona nằm trong `allowed_personas_json` và gọi `POST /auth/me/active-persona` (`AC-ROLE-02`).
  - [x] Mọi trang cũ `/app/overview` của `app.js` tiếp tục tải không lỗi console khi chạy dạng ES module.
- **Verification:**
  - [x] Syntax check: `node --check src/projectbrain/server/static/modules/workbench_bridge.js src/projectbrain/server/static/modules/persona_nav.js`
  - [x] Regression check: `pytest tests/test_security_iam_v31.py -v`
- **Dependencies:** `TASK-V31-06`
- **Files likely touched (`5` src):**
  - `src/projectbrain/server/static/vendor/dompurify.min.js` [NEW]
  - `src/projectbrain/server/static/modules/workbench_bridge.js` [NEW]
  - `src/projectbrain/server/static/modules/persona_nav.js` [NEW]
  - `src/projectbrain/server/static/index.html` [MOD]
  - `src/projectbrain/server/static/app.js` [MOD]
- **Estimated scope:** `Medium (5 source files)`

---

## Task `TASK-V31-09`: Giao diện `M3` Document Hub & Cross-Branch Diff Viewer (`SEQ-DOCHUB`)

- **Parallel Group**: `None (Sequential UI after T07 & T08)` · **Channel (`HYBRID_60_DESKTOP`)**: `Channel B (gemini-4-hydrogen, medium)`
- **Description:** Xây dựng `modules/doc_hub.js`, `modules/doc_diff_viewer.js` và cập nhật `style.css` cho `/app/docs` & `/app/docs?view=approvals` (Tech Lead ADR/Contract Approval Queue): cây thư mục theo `scope`/`doc_role`/`source_id`, xem Markdown bằng `renderSafeMarkdown()`, Diff Viewer side-by-side/unified chéo branch/source, Upload New Version prefill, Upload Batch, Trash/Restore, Pinning Selector, và hộp thoại Approve/Rollback/Comment/Baseline.
- **Acceptance criteria:**
  - [x] `/app/docs` hiển thị đầy đủ cây thư mục, bảng phiên bản, thùng rác Archived/Restore, Markdown preview an toàn XSS, Upload prefill & Pinning Selector (`AC-DMS-09`, `AC-SEC-06`).
  - [x] `/app/docs?view=approvals` hiển thị Tech Lead Approval Queue kèm liên kết `supersedes_doc_keys` và nút chuyển trạng thái (`AC-ROLE-02`).
  - [x] `doc_diff_viewer.js` gọi `/sources/documents/{doc_key}/diff` với `source_id`, chọn chéo branch/source và hiển thị banner `provider_used`/`fallback_reason`.
- **Verification:**
  - [x] Syntax check: `node --check src/projectbrain/server/static/modules/doc_hub.js src/projectbrain/server/static/modules/doc_diff_viewer.js`
  - [x] Manual check: Xác nhận `GET /app/docs` và `/static/modules/doc_hub.js` trả HTTP 200; không dùng `innerHTML` chưa qua `escapeHTML`/`renderSafeMarkdown`.
- **Dependencies:** `TASK-V31-07`, `TASK-V31-08`
- **Files likely touched (`3` src):**
  - `src/projectbrain/server/static/modules/doc_hub.js` [NEW]
  - `src/projectbrain/server/static/modules/doc_diff_viewer.js` [NEW]
  - `src/projectbrain/server/static/style.css` [MOD]
- **Estimated scope:** `Medium (3 source files)`

---

## Checkpoint `CP-2`: Wave 1 Sign-Off (Sau Tasks `TASK-V31-06` .. `TASK-V31-09`)
- [x] `pytest tests/test_migration_014_multidb.py tests/test_v31_contracts_and_guards.py tests/test_doc_versioning_v2.py tests/test_doc_governance.py tests/test_branch_doc_promotion.py tests/test_security_iam_v31.py tests/test_dms_routes.py -v` xanh 100%
- [x] Toàn bộ **228+ baseline tests** xanh 100%
- [x] Xác nhận Wave 1 đạt trọn bộ `AC-DMS-01..09` và nền tảng `AC-SEC-01..06`

---

# WAVE 2: BA/RTM, QC/UAT & M8 AI Self-Learning (`M4`, `M5`, `M8`)

## Task `TASK-V31-10`: Lõi `M4` BA Requirements, Re-anchor, OpenAPI Impact & RTM (`WAVE2-ENGINES`)

- **Parallel Group**: `WAVE2-ENGINES` *(Disjoint with `T11`, `T12`, `T13`)* · **Channel (`HYBRID_60_DESKTOP`)**: `Channel B (gemini-4-hydrogen, high)`
- **Description:** Xây dựng `graphify_engine/ba_rtm.py` gồm CRUD `requirements` + `requirement_revisions` + `requirement_links`, trích xuất Gherkin EN/VI/JA, luồng Re-anchor theo `unit_sha256` giữ nguyên links khi tài liệu lên `v2`, `analyze_document_version_impact()` (nạp subgraph đúng 1 lần + structural OpenAPI breaking-change detector + gọi `tenant_manager.analyze_cross_source_impact()` + `brain.planner` Test DAG), và RTM builder (nhận `UATStatusProvider`) + xuất `.xlsx` chống formula injection.
- **Acceptance criteria:**
  - [x] `reanchor_requirement()` chuyển neo `(doc_version, unit_index, unit_sha256)` sang `v2`, ghi `requirement_revisions`, và giữ nguyên 100% `requirement_links` (`AC-BA-01`).
  - [x] `build_rtm()` phân loại chính xác `Covered`/`Orphan`/`Untested`/`Drifted` (tích hợp `UATStatusProvider`) và `export_rtm_xlsx()` tạo >= 2 sheets đã escape formula (`AC-BA-02`, `AC-SEC-04`).
  - [x] `analyze_document_version_impact()` phát hiện breaking changes cấu trúc OpenAPI, gọi `tenant_manager.analyze_cross_source_impact()` và chỉ gọi `store.get_resolved_subgraph()` đúng 1 lần (`AC-BA-04`).
- **Verification:**
  - [x] Tests pass: `pytest tests/test_ba_rtm.py -v`
- **Dependencies:** `CP-2`
- **Files likely touched (`1` src + `1` test):**
  - `src/projectbrain/graphify_engine/ba_rtm.py` [NEW]
  - `tests/test_ba_rtm.py` [NEW]
- **Estimated scope:** `Medium (1 source file, 1 test file)`

---

## Task `TASK-V31-11`: Lõi `M5` QC/UAT, Hợp nhất `brain.rca` & `defusedxml` (`WAVE2-ENGINES`)

- **Parallel Group**: `WAVE2-ENGINES` *(Disjoint with `T10`, `T12`, `T13`)* · **Channel (`HYBRID_60_DESKTOP`)**: `Channel B (gemini-4-hydrogen, high)`
- **Description:** Xây dựng `graphify_engine/qc_uat.py` (`uat_cycles` với cả QC & Client sign-off độc lập, `uat_executions` có `priority`/`retest_count`/`retest_ready`/`fix_commit_sha`, `clone_uat_cycle()`, triển khai `UATStatusProvider`, `suggest_testcases_from_diff()` có zero-key EN/VI/JA heuristic fallback), cập nhật `brain_consumer_plugins.py` (hợp nhất `brain.rca` lên `core.db.db` + `severity`/`status`/`resolved_at`/`uat_execution_id`; `brain.oracle` chỉ dùng `M8` cho `explanation`/remediation sau phán quyết tất định), và chuyển XML parser trong `etl_and_flow_plugins.py` sang `defusedxml`.
- **Acceptance criteria:**
  - [x] `clone_uat_cycle()` hỗ trợ đúng 3 mode (`retest_failed_and_impacted`, `carry_passed`, `full`), tăng `retest_count` và liên kết `parent_cycle_id` (`AC-QC-03`).
  - [x] `suggest_testcases_from_diff()` trích xuất được test case từ Gherkin EN/VI/JA & bảng điều kiện biên khi không có API key và trả rõ `provider_used`/`fallback_reason` (`AC-QC-02`).
  - [x] `brain.rca` lưu thống nhất vào `v3_rca_incidents` trên `core.db.db` (`AC-QC-04`); `brain.oracle` không bao giờ cho quy tắc `M8`/prompt injection ghi đè phán quyết tất định (`AC-SEC-06`, `AC-LEARN-02`); `etl_and_flow_plugins.py` chặn XXE bằng `defusedxml` (`AC-SEC-04`).
- **Verification:**
  - [x] Tests pass: `pytest tests/test_qc_uat.py tests/test_brain_consumer_plugins.py tests/test_etl_and_flow_plugins.py -v`
- **Dependencies:** `CP-2`
- **Files likely touched (`3` src + `1` test):**
  - `src/projectbrain/graphify_engine/qc_uat.py` [NEW]
  - `src/projectbrain/plugins/builtins/brain_consumer_plugins.py` [MOD]
  - `src/projectbrain/plugins/builtins/etl_and_flow_plugins.py` [MOD]
  - `tests/test_qc_uat.py` [NEW]
- **Estimated scope:** `Medium (3 source files, 1 test file)`

---

## Task `TASK-V31-12`: Lõi `M8` AI Self-Learning Engine & HSG Quarantine (`WAVE2-ENGINES`)

- **Parallel Group**: `WAVE2-ENGINES` *(Disjoint with `T10`, `T11`, `T13`)* · **Channel (`HYBRID_60_DESKTOP`)**: `Channel A (gemini-desktop-app — 1/1 in group)` / fallback `gemini-4-neon (high)`
- **Description:** Xây dựng `graphify_engine/learning_engine.py` và mở rộng `memory/hsg.py`: thêm `salience` override & `skip_simhash_dedup=True` cho `add_hsg_memory`, lọc `memories.meta` ngay trong `hsg_query()` / `_memory_matches_source_target()`, cài đặt đầy đủ `ai_feedback_records`, `learned_knowledge_rules` (cấp mã `LR-xxx` an toàn đồng thời + commit trước HSG), kiểm tra xung đột + `supersede_rule_ids`, `learned_rule_votes` chống spam (`>= 2` user độc lập), 3 bước Full HSG Purge (`deleteVectors` + `q.del_mem` + `invalidate_source_query_cache`), doc-staleness auto-revalidation, triển khai `LearnedRulesProvider`, và ma trận truy vết trách nhiệm (`attribution`).
- **Acceptance criteria:**
  - [x] Góp ý `pending_review` không xuất hiện trong `LearnedRulesProvider` hoặc `hsg_query()`; self-approval bị chặn `403`; conflict check trả `conflicts[]` và `supersede_rule_ids` chạy đủ 3-step purge (`AC-LEARN-01`, `AC-LEARN-02`).
  - [x] Quy tắc duyệt xong được lưu vào `learned_knowledge_rules` trước rồi mới ghi HSG `reflective` với `salience=0.95` & `skip_simhash_dedup=True`; đổi `target_unit_sha256` tự động chuyển `needs_revalidation` + purge (`AC-LEARN-03`).
  - [x] `rate` dùng `learned_rule_votes` duy nhất mỗi `(project_id, rule_id, actor_username)`, chỉ auto-revalidate khi `COUNT(DISTINCT actor_username) >= 2` & vượt ngưỡng; `revoke`/`needs_revalidation`/`supersede` đều chạy đủ 3 bước purge + audit (`AC-LEARN-04`, `AC-LEARN-05`).
- **Verification:**
  - [x] Tests pass: `pytest tests/test_learning_engine.py -v`
- **Dependencies:** `CP-2`
- **Files likely touched (`2` src + `1` test):**
  - `src/projectbrain/graphify_engine/learning_engine.py` [NEW]
  - `src/projectbrain/memory/hsg.py` [MOD]
  - `tests/test_learning_engine.py` [NEW]
- **Estimated scope:** `Medium (2 source files, 1 test file)`

---

## Task `TASK-V31-13`: 5 Bộ cầu nối Tracker (`TrackerBridgePlugin`) & Webhook Sync-Back (`WAVE2-ENGINES`)

- **Parallel Group**: `WAVE2-ENGINES` *(Disjoint with `T10`, `T11`, `T12`)* · **Channel (`HYBRID_60_DESKTOP`)**: `Channel B (gemini-4-hydrogen, high)`
- **Description:** Xây dựng `plugins/builtins/tracker_bridges.py` với 5 adapters (`openproject`, `jira`, `linear`, `github_issues`, `gitlab_issues`) dùng `_validate_outbound_url()` (chống SSRF/IMDS, tắt redirect), mã hóa secret, xác thực HMAC-SHA256 300s + nonce và sync-back `uat_executions.status = 'retest_ready'` + `fix_commit_sha`; đăng ký trong `plugins/builtins/__init__.py`; cập nhật `server/routes/plugins_v3.py` mở rộng `_redact_plugin_config()`, gắn `brain.rca` dùng `core.db.db` trên SQLite multi-DB, và thêm route webhook/push tracker.
- **Acceptance criteria:**
  - [x] `PluginRegistry` phát hiện đủ 5 adapters thuộc `PluginCategory.TRACKER_BRIDGE`; đẩy ticket thành công qua mock HTTP transport (`AC-PM-04`).
  - [x] Chặn Private IP / `169.254.169.254` / redirect; từ chối `401` khi HMAC sai hoặc quá 300s/trùng nonce; webhook hợp lệ đổi `uat_executions.status = 'retest_ready'` kèm `fix_commit_sha` (`AC-PM-04`, `AC-SEC-05`).
  - [x] `_redact_plugin_config()` che kín mọi secret/token của tracker; `brain.rca` qua `/v3/rca/triage` ghi vào `core.db.db` (`AC-QC-04`, `AC-SEC-05`).
- **Verification:**
  - [x] Tests pass: `pytest tests/test_tracker_bridges.py tests/test_v3_plugin_integration.py -v`
- **Dependencies:** `CP-2`
- **Files likely touched (`3` src + `1` test):**
  - `src/projectbrain/plugins/builtins/tracker_bridges.py` [NEW]
  - `src/projectbrain/plugins/builtins/__init__.py` [MOD]
  - `src/projectbrain/server/routes/plugins_v3.py` [MOD]
  - `tests/test_tracker_bridges.py` [NEW]
- **Estimated scope:** `Medium (3 source files, 1 test file)`

---

## Checkpoint `CP-3`: Sau Tasks `TASK-V31-10` .. `TASK-V31-13` (Wave 2 Engines & Trackers)
- [x] `pytest tests/test_ba_rtm.py tests/test_qc_uat.py tests/test_learning_engine.py tests/test_tracker_bridges.py -v` xanh 100%
- [x] Không có lỗi hồi quy trên `test_brain_consumer_plugins.py`, `test_etl_and_flow_plugins.py`, `test_v3_plugin_integration.py`

---

## Task `TASK-V31-14`: Tuyến đường REST `M4` BA Requirements, RTM & Impact (`WAVE2-APIS`)

- **Parallel Group**: `WAVE2-APIS` *(Disjoint with `T15`, `T16`)* · **Channel (`HYBRID_60_DESKTOP`)**: `Channel B (gemini-4-hydrogen, medium)`
- **Description:** Tạo `server/routes/ba.py` cung cấp `/ba/requirements/*`, `/ba/requirements/extract-from-doc`, `/ba/requirements/{id}/reanchor`, `/ba/requirements/{id}/links`, `/ba/rtm`, `/ba/rtm/export.xlsx`, và `/sources/documents/{doc_key}/impact` với kiểm tra capability (`req:write`, `rtm:export`), bắt buộc `project_id`, và chặn `portal:only`.
- **Acceptance criteria:**
  - [x] Mọi route yêu cầu `project_id`, kiểm tra `is_project_allowed()` & `_require_capability()`, trả `403` cho `portal:only`.
  - [x] `GET /ba/rtm/export.xlsx` trả tệp `.xlsx` hợp lệ có header `Content-Disposition: attachment` và đã trung hòa formula (`AC-BA-01`, `AC-BA-02`, `AC-BA-04`).
- **Verification:**
  - [x] Tests pass: `pytest tests/test_ba_routes.py -v`
- **Dependencies:** `CP-3` (`TASK-V31-10`)
- **Files likely touched (`1` src + `1` test):**
  - `src/projectbrain/server/routes/ba.py` [NEW]
  - `tests/test_ba_routes.py` [NEW]
- **Estimated scope:** `Small (1 source file, 1 test file)`

---

## Task `TASK-V31-15`: Tuyến đường REST `M5` QC/UAT, Diff-to-Tests & RCA (`WAVE2-APIS`)

- **Parallel Group**: `WAVE2-APIS` *(Disjoint with `T14`, `T16`)* · **Channel (`HYBRID_60_DESKTOP`)**: `Channel B (gemini-4-hydrogen, medium)`
- **Description:** Tạo `server/routes/qa_uat.py` cung cấp `/qa/uat/cycles*`, `/qa/uat/cycles/{id}/clone`, `/qa/uat/cycles/{id}/executions`, `/qa/uat/executions/{id}`, `/qa/uat/cycles/{id}/signoff`, `/qa/suggest-testcases-from-diff`, và `/qa/rca/incidents*` (gồm nút đẩy ticket qua `TrackerBridgePlugin`).
- **Acceptance criteria:**
  - [x] Toàn bộ route kiểm tra `project_id`, `WHERE id = ? AND project_id = ?`, quyền `uat:write`/`uat:signoff`/`qa:rca`/`tracker:push`, và chặn seed token khi `signoff` (`AC-QC-02`, `AC-QC-03`, `AC-QC-04`, `AC-PM-04`).
- **Verification:**
  - [x] Tests pass: `pytest tests/test_qa_uat_routes.py -v`
- **Dependencies:** `CP-3` (`TASK-V31-11`, `TASK-V31-13`)
- **Files likely touched (`1` src + `1` test):**
  - `src/projectbrain/server/routes/qa_uat.py` [NEW]
  - `tests/test_qa_uat_routes.py` [NEW]
- **Estimated scope:** `Small (1 source file, 1 test file)`

---

## Task `TASK-V31-16`: Tuyến đường REST `M8` Learning & Tiêm Ngữ cảnh AI Nonce (`WAVE2-APIS`)

- **Parallel Group**: `WAVE2-APIS` *(Disjoint with `T14`, `T15`)* · **Channel (`HYBRID_60_DESKTOP`)**: `Channel A (gemini-desktop-app — 1/1 in group)` / fallback `gemini-4-neon (high)`
- **Description:** Tạo `server/routes/learning.py` (8 endpoints `/learning/*` theo Spec Mục 5.6.B) và nâng cấp `ai/runtime_settings.py` để mang `(project_id, persona, visibility_filter)`, tiêm khối `<pb_learned_rules_{nonce}>` phi-chỉ-lệnh, bọc tài liệu bằng `<pb_doc_nonce_...>`, gỡ ảnh URL ngoài khỏi Markdown sinh ra, trả `applied_learned_rules[]`, và mở rộng `sanitize_secret()` che thêm prefix token tracker.
- **Acceptance criteria:**
  - [x] Đủ 8 endpoints `/learning/*` tuân chặt quy tắc quyền (`client` chỉ gửi `/feedback` với `visibility='client_visible'` + strip `requirement_id`/`source_memory_ids`, xem `/feedback` & `/rules` `client_visible`; bị chặn `403` trên `/review`, `/rate`, `/revoke`, `/attribution`) (`AC-LEARN-01..05`).
  - [x] `ai/runtime_settings.py` tiêm `<pb_learned_rules_{nonce}>` theo `visibility_filter`, trả `applied_learned_rules[]`, và che prefix `ghp_`/`glpat-`/`lin_api_`/`ATATT3` (`AC-LEARN-02`, `AC-LEARN-03`, `AC-SEC-05`, `AC-SEC-06`).
- **Verification:**
  - [x] Tests pass: `pytest tests/test_learning_routes.py tests/test_ai_provider_settings.py -v`
- **Dependencies:** `CP-3` (`TASK-V31-12`)
- **Files likely touched (`2` src + `1` test):**
  - `src/projectbrain/server/routes/learning.py` [NEW]
  - `src/projectbrain/ai/runtime_settings.py` [MOD]
  - `tests/test_learning_routes.py` [NEW]
- **Estimated scope:** `Medium (2 source files, 1 test file)`

---

## Task `TASK-V31-17`: Giao diện `M4` BA Requirements, RTM & Spec Studio (`WAVE2-UI`)

- **Parallel Group**: `WAVE2-UI` *(Disjoint with `T18`, `T19`)* · **Channel (`HYBRID_60_DESKTOP`)**: `Channel B (gemini-4-hydrogen, medium)`
- **Description:** Xây dựng 3 ES modules cho BA Workspace: `ba_workspace.js` (`/app/ba/requirements` + Re-anchor Banner + Pre-Approval Impact Drawer), `ba_rtm.js` (`/app/ba/rtm` + bộ lọc trạng thái + xuất `.xlsx`), và `spec_studio.js` (`/app/copilot` hỗ trợ 8+ mẫu từ `/dms/templates` + `save_as_doc` + xem trước DOMPurify).
- **Acceptance criteria:**
  - [x] BA tạo/trích xuất requirement, bấm 1-click Re-anchor khi tài liệu lên `v2`, mở Pre-Approval Impact Drawer xem OpenAPI breaking changes (`AC-BA-01`, `AC-BA-04`).
  - [x] Bảng RTM lọc `all|orphan|untested|drifted|unapproved` và tải `.xlsx`; Spec Studio hiển thị 8+ mẫu và bật `save_as_doc` (`AC-BA-02`, `AC-BA-03`).
- **Verification:**
  - [x] Syntax check: `node --check src/projectbrain/server/static/modules/ba_workspace.js src/projectbrain/server/static/modules/ba_rtm.js src/projectbrain/server/static/modules/spec_studio.js`
- **Dependencies:** `TASK-V31-08`, `TASK-V31-14`
- **Files likely touched (`3` src):**
  - `src/projectbrain/server/static/modules/ba_workspace.js` [NEW]
  - `src/projectbrain/server/static/modules/ba_rtm.js` [NEW]
  - `src/projectbrain/server/static/modules/spec_studio.js` [NEW]
- **Estimated scope:** `Medium (3 source files)`

---

## Task `TASK-V31-18`: Giao diện `M5` QC Workbench, UAT & RCA Board (`WAVE2-UI`)

- **Parallel Group**: `WAVE2-UI` *(Disjoint with `T17`, `T19`)* · **Channel (`HYBRID_60_DESKTOP`)**: `Channel A (gemini-desktop-app — 1/1 in group)` / fallback `gemini-4-hydrogen (high)`
- **Description:** Xây dựng 3 ES modules cho QC Suite: `qc_workbench.js` (`/app/qa/workbench` — ETL Importer kéo-thả, Vis.js Flow Graph dùng **DOM-node tooltips** chống XSS, AI Oracle Judge bảng Assertion + banner `provider_used`/`fallback_reason`, Test DAG & Script Cache Inspector, Diff-to-Testcase), `qc_uat.js` (`/app/qa/uat` — Cycles, Clone Regression Loop, Executions `P0..P3`/`retest_ready`, QC Sign-off), và `qc_rca.js` (`/app/qa/rca` — RCA Triage Board + nút đẩy Tracker).
- **Acceptance criteria:**
  - [x] Không còn thẻ `<pre>` JSON thô trên toàn bộ `/app/qa/*`; tooltip Vis.js dựng hoàn toàn bằng `document.createElement` (`AC-QC-01`, `AC-SEC-06`).
  - [x] Diff-to-Testcase hiển thị minh bạch `provider_used`/`fallback_reason`; UAT hỗ trợ Clone & Sign-off; RCA Board hỗ trợ lọc & 1-click đẩy Tracker (`AC-QC-02`, `AC-QC-03`, `AC-QC-04`).
- **Verification:**
  - [x] Syntax check: `node --check src/projectbrain/server/static/modules/qc_workbench.js src/projectbrain/server/static/modules/qc_uat.js src/projectbrain/server/static/modules/qc_rca.js`
- **Dependencies:** `TASK-V31-08`, `TASK-V31-15`
- **Files likely touched (`3` src):**
  - `src/projectbrain/server/static/modules/qc_workbench.js` [NEW]
  - `src/projectbrain/server/static/modules/qc_uat.js` [NEW]
  - `src/projectbrain/server/static/modules/qc_rca.js` [NEW]
- **Estimated scope:** `Medium (3 source files)`

---

## Task `TASK-V31-19`: Giao diện `M8` Learning Hub & Inline Feedback Widget (`WAVE2-UI`)

- **Parallel Group**: `WAVE2-UI` *(Disjoint with `T17`, `T18`)* · **Channel (`HYBRID_60_DESKTOP`)**: `Channel B (gemini-4-hydrogen, medium)`
- **Description:** Xây dựng `modules/learning_hub.js` (`/app/learning` với 3 sub-tab: *Review Queue* kèm conflict preview `dry_run`, *Learned Rules Registry* kèm Revoke, *Accountability & Attribution Ledger* kèm xuất CSV/XLSX) và `modules/feedback_widget.js` (widget tái sử dụng gắn lên mọi thẻ AI hiển thị clickable Attribution Badges + `👍`/`👎`, tự động ẩn nút `👍`/`/rate` khi `portal:only`).
- **Acceptance criteria:**
  - [x] `/app/learning` hiển thị đủ 3 sub-tab với thông tin `Ai góp ý / Ai duyệt / Ai chịu trách nhiệm` và lịch sử `superseded_by_rule_id` (`AC-LEARN-01`, `AC-LEARN-04`).
  - [x] `feedback_widget.js` ẩn nút `👍` (không gọi `/rate`) khi tài khoản có capability `portal:only` và chỉ giữ `👎 Báo sai / Góp ý` → `POST /learning/feedback` (`AC-LEARN-05`).
- **Verification:**
  - [x] Syntax check: `node --check src/projectbrain/server/static/modules/learning_hub.js src/projectbrain/server/static/modules/feedback_widget.js`
- **Dependencies:** `TASK-V31-08`, `TASK-V31-16`
- **Files likely touched (`2` src):**
  - `src/projectbrain/server/static/modules/learning_hub.js` [NEW]
  - `src/projectbrain/server/static/modules/feedback_widget.js` [NEW]
- **Estimated scope:** `Small (2 source files)`

---

## Checkpoint `CP-4`: Wave 2 Sign-Off (Sau Tasks `TASK-V31-14` .. `TASK-V31-19`)
- [x] `pytest tests/test_ba_rtm.py tests/test_ba_routes.py tests/test_qc_uat.py tests/test_qa_uat_routes.py tests/test_learning_engine.py tests/test_learning_routes.py tests/test_tracker_bridges.py -v` xanh 100%
- [x] Toàn bộ Wave 1 tests & **228+ baseline tests** vẫn xanh 100%
- [x] Xác nhận Wave 2 đạt trọn bộ `AC-BA-01..04`, `AC-QC-01..04`, `AC-LEARN-01..05`

---

# WAVE 3: PM Release Intelligence, Client Portal, MCP/CLI Parity & Final Verification (`M6`, `M7`)

## Task `TASK-V31-20`: `M6` PM Release Hub, Governed Waivers & Jailed KB Exports (`WAVE3-BACKEND`)

- **Parallel Group**: `WAVE3-BACKEND` *(Disjoint with `T21`)* · **Channel (`HYBRID_60_DESKTOP`)**: `Channel A (gemini-desktop-app — 1/1 in group)` / fallback `gemini-4-neon (high)`
- **Description:** Xây dựng `graphify_engine/pm_release.py` (Release Gate phân tầng `P0..P3` + `blocked_pct` + QC & Client Sign-off song song + `trend_delta`, `release_waivers` ký kép cho `critical`, Auto Release Notes kèm `client_summary` ép `visibility_filter='client_visible'`, Risk & Drift Radar tích hợp cảnh báo `M8`), mở rộng `server/routes/pm.py` (giữ tương thích ngược `PMDocRequest` 8+ loại + `save_as_doc`, thêm 4 endpoints release/risk, truyền `(project_id, persona, visibility_filter)` vào `pm_search`), và thêm `/kb/exports/list` & `/kb/exports/download` cách ly theo project trong `server/routes/kb.py`.
- **Acceptance criteria:**
  - [x] `GET /pm/release-readiness` trả điểm 0–100, `P0..P3`, `blocked_pct`, QC+Client sign-off, `trend_delta`; `POST /pm/release-readiness/waive` đòi ký kép cho `critical` và chuyển `NO_GO` → `GO (With N Waivers)` (`AC-PM-01`).
  - [x] `POST /pm/release-notes/generate` lọc sạch quy tắc `internal` khi tạo `client_summary` dù caller là `pm`/`admin`, và hỗ trợ `save_as_doc` (`AC-PM-02`, `AC-LEARN-02`); `PMDocRequest` tương thích ngược 100% (`AC-BA-03`).
  - [x] `/kb/exports/list` & `/download` cách ly tuyệt đối theo `docs/kb/<sanitized_project_id>/exports/`, chặn traversal/symlink `400` (`AC-PM-03`, `AC-SEC-04`).
- **Verification:**
  - [x] Tests pass: `pytest tests/test_pm_release.py tests/test_kb_routes.py -v`
- **Dependencies:** `CP-4`
- **Files likely touched (`3` src + `1` test):**
  - `src/projectbrain/graphify_engine/pm_release.py` [NEW]
  - `src/projectbrain/server/routes/pm.py` [MOD]
  - `src/projectbrain/server/routes/kb.py` [MOD]
  - `tests/test_pm_release.py` [NEW]
- **Estimated scope:** `Medium (3 source files, 1 test file)`

---

## Task `TASK-V31-21`: `M7` Client Portal API & Conditional Q1 Governance Auto-Seed (`WAVE3-BACKEND`)

- **Parallel Group**: `WAVE3-BACKEND` *(Disjoint with `T20`)* · **Channel (`HYBRID_60_DESKTOP`)**: `Channel B (gemini-4-hydrogen, high)`
- **Description:** Tạo `server/routes/portal.py` (`/portal/summary`, `/portal/uat/cycles/{cycle_id}/client-signoff` bất biến `409` chỉ ghi 4 cột `client_signoff_*`, `/portal/release-pack.zip` gom Approved Specs + Release Notes + RTM Summary + UAT Certificate), và cập nhật `server/routes/master_topology.py` + `graphify_engine/hub_bootstrap.py` thực thi Q1 conditional auto-seed cho `project_governance_policies` mà không phá vỡ các bài test bootstrap không auth.
- **Acceptance criteria:**
  - [x] `/portal/summary` & `/portal/release-pack.zip` chỉ trả tài liệu `active` + `approved`/`auto_approved` và `client_summary`; tuyệt đối không lộ `draft`, `internal` comments/rules hay codebase (`AC-ROLE-01`).
  - [x] `POST /portal/uat/cycles/{id}/client-signoff` kiểm tra `project_id`, `cycle_type IN ('uat','release_gate')`, `status IN ('signoff_ready','signed_off')`, `len(notes) <= 2000`, và trả `409 Conflict` nếu đã ký trước đó (`AC-ROLE-01`, `AC-SEC-01`).
  - [x] `master_topology.py` & `hub_bootstrap.py` chỉ auto-seed `require_doc_approval=1` khi có auth hoặc `PB_REQUIRE_REST_AUTH=true`/`PB_REQUIRE_DOC_APPROVAL=true` — giữ 100% `test_agent_hub_bootstrap.py` & `test_project_sources_isolation.py` xanh.
- **Verification:**
  - [x] Tests pass: `pytest tests/test_portal_routes.py tests/test_agent_hub_bootstrap.py tests/test_project_sources_isolation.py -v`
- **Dependencies:** `CP-4`
- **Files likely touched (`3` src + `1` test):**
  - `src/projectbrain/server/routes/portal.py` [NEW]
  - `src/projectbrain/server/routes/master_topology.py` [MOD]
  - `src/projectbrain/graphify_engine/hub_bootstrap.py` [MOD]
  - `tests/test_portal_routes.py` [NEW]
- **Estimated scope:** `Medium (3 source files, 1 test file)`

---

## Task `TASK-V31-22`: Đồng bộ FastMCP (9 Tools Mới + 2 Nâng cấp) & CLI (10 Lệnh Mới) (`WAVE3-PARITY-UI`)

- **Parallel Group**: `WAVE3-PARITY-UI` *(Disjoint with `T23`)* · **Channel (`HYBRID_60_DESKTOP`)**: `Channel B (gemini-4-hydrogen, high)`
- **Description:** Cập nhật `ai/mcp.py` (sửa `parse_tenant_spec` + thêm `source_id`/`ToolAnnotations` cho 2 doc tools cũ, chuyển `projectbrain_cross_source_impact` sang gọi `tenant_manager.analyze_cross_source_impact()`, bổ sung đủ 9 MCP tools mới kèm `ToolAnnotations(readOnlyHint=...)` và kiểm tra `ContextVar`, gọi `pm_release.py` đã sẵn sàng từ `TASK-V31-20`) và `main.py` (bổ sung đủ 10 lệnh CLI mới + đăng ký cờ vào `_CLI_VALUE_FLAGS`).
- **Acceptance criteria:**
  - [x] Đủ 9 MCP tools mới (`get_document_content`, `rollback_document_version`, `analyze_document_impact`, `query_rtm`, `get_release_readiness`, `get_uat_status`, `submit_feedback`, `query_learned_rules`, `trace_feedback_attribution`) và 2 tools cũ có `source_id` hoạt động cả local lẫn remote HTTP (`AC-ROLE-03`, `AC-DMS-02`, `AC-LEARN-04`).
  - [x] Đủ 10 CLI commands (`list-docs`, `doc-versions`, `doc-diff`, `doc-rollback`, `doc-export`, `sync-docs`, `release-readiness`, `feedback-list`, `learning-rules`, `learning-attribution`) chạy sạch với `--json` và kiểm chứng lỗi đầy đủ (`AC-ROLE-03`, `AC-DMS-08`).
- **Verification:**
  - [x] Tests pass: `pytest tests/test_mcp_cli_v31.py tests/test_cross_source_retrieval_mcp.py tests/test_mcp_integration.py -v`
- **Dependencies:** `TASK-V31-20`, `TASK-V31-21`
- **Files likely touched (`2` src + `1` test):**
  - `src/projectbrain/ai/mcp.py` [MOD]
  - `src/projectbrain/main.py` [MOD]
  - `tests/test_mcp_cli_v31.py` [NEW]
- **Estimated scope:** `Medium (2 source files, 1 test file)`

---

## Task `TASK-V31-23`: Giao diện `M6`/`M7`, Đa ngôn ngữ `i18n` & Nối tuyến SPA Hoàn chỉnh (`WAVE3-PARITY-UI`)

- **Parallel Group**: `WAVE3-PARITY-UI` *(Disjoint with `T22`)* · **Channel (`HYBRID_60_DESKTOP`)**: `Channel A (gemini-desktop-app — 1/1 in group)` / fallback `gemini-4-neon (medium)`
- **Description:** Xây dựng `modules/pm_release_hub.js` (`/app/pm/release-gate`, `/app/pm/release-notes`, Office Export Center, Risk Radar), `modules/client_portal.js` (`/app/portal` với Approved Docs, `client_summary`, Client UAT Sign-off, bình luận/góp ý `client_visible`, nút 1-click `release-pack.zip`), `modules/i18n.js` (`en`/`vi`/`ja` đồng bộ `ui_preferences_json.locale`), và cập nhật `index.html` + `app.js` đăng ký đủ toàn bộ 11 SPA routes mới, gắn `feedback_widget.js` trên mọi thẻ AI, và tự động điều hướng `client` về `/app/portal`.
- **Acceptance criteria:**
  - [x] Toàn bộ 11 SPA routes (`/app/docs`, `/app/ba/requirements`, `/app/ba/rtm`, `/app/copilot`, `/app/pm/release-gate`, `/app/pm/release-notes`, `/app/qa/workbench`, `/app/qa/uat`, `/app/qa/rca`, `/app/learning`, `/app/portal`) điều hướng mượt qua `PBWorkbench.registerRoutes` (`AC-PM-01..03`, `AC-ROLE-01`, `AC-ROLE-02`).
  - [x] `/app/portal` hỗ trợ chuyển ngôn ngữ `en`/`vi`/`ja`, bấm Client UAT Sign-off, gửi bình luận/feedback `client_visible` và tải `release-pack.zip` (`AC-ROLE-01`).
  - [x] `feedback_widget.js` gắn đầy đủ lên mọi thẻ phản hồi AI mà không gây lỗi JS console.
- **Verification:**
  - [x] Syntax check: `node --check src/projectbrain/server/static/modules/pm_release_hub.js src/projectbrain/server/static/modules/client_portal.js src/projectbrain/server/static/modules/i18n.js`
  - [x] Manual check: Xác nhận tất cả 11 SPA routes trả HTTP 200 qua FastAPI `TestClient`.
- **Dependencies:** `TASK-V31-20`, `TASK-V31-21`
- **Files likely touched (`5` src):**
  - `src/projectbrain/server/static/modules/pm_release_hub.js` [NEW]
  - `src/projectbrain/server/static/modules/client_portal.js` [NEW]
  - `src/projectbrain/server/static/modules/i18n.js` [NEW]
  - `src/projectbrain/server/static/index.html` [MOD]
  - `src/projectbrain/server/static/app.js` [MOD]
- **Estimated scope:** `Medium (5 source files)`

---

## Task `TASK-V31-24`: Bộ Kiểm thử Tấn công Bảo mật, Multi-DB & Cổng Nghiệm thu 35-AC E2E (`SEQ-VERIFY`)

- **Parallel Group**: `None (Final Security & E2E Gate)` · **Channel (`HYBRID_60_DESKTOP`)**: `Channel B (gemini-4-carbon, high — Rule 1 Security Locked)`
- **Description:** Viết `tests/test_security_dms_v2.py` kiểm chứng toàn diện mọi vector tấn công `AC-SEC-01..06` (bao gồm assert cả 5 router mới đều đã mount trong `create_app()`, không tồn tại cross-DB JOIN, chuỗi hash-chain `governance_audit_logs` hợp lệ) và `tests/test_e2e_v31_suite.py` chạy trọn vòng đời doanh nghiệp từ Upload → Mandatory Approve → BA RTM & Re-anchor → QC UAT Clone + Client Sign-off → M8 Feedback Self-Learning + Staleness/Revoke → PM Release Gate + Dual Waiver → Portal Release Pack ZIP; chạy hồi quy toàn kho (`228+` baseline + toàn bộ test `v3.1.0`).
- **Acceptance criteria:**
  - [x] Toàn bộ vector `AC-SEC-01..06` đều được kiểm chứng tự động và xanh 100% (`tests/test_security_dms_v2.py`).
  - [x] Kịch bản E2E trọn vòng đời 8 module xanh 100% ở chế độ offline/zero-key (`tests/test_e2e_v31_suite.py`).
  - [x] Toàn bộ `35/35` ACs và **228+ baseline tests** xanh 100% không sửa xóa bất kỳ test cũ nào.
- **Verification:**
  - [x] Security & E2E: `pytest tests/test_security_dms_v2.py tests/test_e2e_v31_suite.py -v`
  - [x] Full Regression: `pytest -v`
- **Dependencies:** `TASK-V31-22`, `TASK-V31-23`
- **Files likely touched (`0` src + `2` test):**
  - `tests/test_security_dms_v2.py` [NEW]
  - `tests/test_e2e_v31_suite.py` [NEW]
- **Estimated scope:** `Medium (2 test files)`

---

## Checkpoint `CP-5`: Cổng Phát hành Cuối cùng `v3.1.0` (Final Release Gate)
- [x] Toàn bộ `pytest -v` xanh 100% (`228+` baseline tests + `15` bộ test mới của `v3.1.0`)
- [x] Đủ `35 / 35` tiêu chí nghiệm thu (`AC-DMS-01..09`, `AC-SEC-01..06`, `AC-PM-01..04`, `AC-BA-01..04`, `AC-QC-01..04`, `AC-ROLE-01..03`, `AC-LEARN-01..05`) được xác minh
- [x] Cả 5 router mới (`docs_governance`, `ba`, `qa_uat`, `learning`, `portal`) được mount sạch trong `create_app()` với `0` lỗi import
- [x] Sẵn sàng bàn giao sang Stage 5 (`/pb-review`) và Stage 6 (`/pb-security`)
