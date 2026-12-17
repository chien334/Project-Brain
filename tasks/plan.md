# Kế hoạch Triển khai Điều hành (Executive Implementation Plan): Project-Brain `v3.1.0` — DMS v2 & Bộ Công cụ Stakeholders

> **Tài liệu Kế hoạch Chuẩn (Canonical Architecture & DAG Plan)**: [`docs/plans/doc-versioning-and-stakeholder-suite.plan.md`](file:///Users/macbbook/SourceCodes/Project-Brain/docs/plans/doc-versioning-and-stakeholder-suite.plan.md)  
> **Đặc tả Đã phê duyệt (Approved Spec v1.3)**: [`docs/specs/doc-versioning-and-stakeholder-suite.spec.md`](file:///Users/macbbook/SourceCodes/Project-Brain/docs/specs/doc-versioning-and-stakeholder-suite.spec.md)  
> **Danh sách Tác vụ Chi tiết (Task List Target)**: [`tasks/todo.md`](file:///Users/macbbook/SourceCodes/Project-Brain/tasks/todo.md)

---

## Tổng quan (Overview)

Bản phát hành **`v3.1.0`** nâng cấp Project-Brain từ nền tảng lưu trữ/KB `v3.0` lên **Enterprise DMS v2 & Role-Based Stakeholder Platform** gồm đủ **8 module không chu trình (`M1..M8`)**, bao phủ **15 khoảng trống (`GAP-01..GAP-15`)** và **35 tiêu chí nghiệm thu (`AC-*`)** qua **3 Waves**, **24 tác vụ nguyên tử (`TASK-V31-01` .. `TASK-V31-24`, quy mô `S`/`M`, tối đa `5` tệp nguồn/tác vụ)** và **5 cột mốc kiểm chứng (`CP-1` .. `CP-5`)**. Toàn bộ **7 `parallel_group`** đều bảo đảm bất biến **0 tệp chồng lấn (strictly disjoint)** và tương thích ngược **100% với 228+ baseline tests**.

---

## Quyết định Kiến trúc Chính (Architecture Decisions)

1. **Khóa 5 Quyết định Nghiệp vụ (`Q1..Q5`)**:
   - **Q1**: Mặc định bật `require_doc_approval=true` cho tài liệu quản trị & dùng chung (Web UI `auth_method == "session"`, env `PB_REQUIRE_REST_AUTH`/`PB_REQUIRE_DOC_APPROVAL`, dự án mới có auth/env), kèm **Backward Compatibility Guard** giữ nguyên hành vi cũ cho `228+` tests không auth.
   - **Q2**: Lưu blob gốc cục bộ tại `.projectbrain/doc_blobs/<sanitized_project_id>/` với path jail (`is_relative_to` + `not is_symlink`).
   - **Q3 & Q4**: Tài khoản `reader` chưa gán persona mặc định ánh xạ sang `client` (`portal:only`, Least Privilege); chặn mặc định toàn bộ route nội bộ & `/kb/exports/*`, chỉ mở GET tài liệu đã duyệt và đúng 3 POST trong `_CLIENT_ALLOWED_WRITE_PATTERNS` (`comments`, `learning/feedback`, `portal/uat/cycles/{id}/client-signoff` bất biến `409`).
   - **Q5**: Triển khai trọn bộ 8 modules (`M1..M8`) xuyên suốt 3 Waves.
2. **Kiến trúc Multi-DB 3 tầng & Cấm Cross-DB SQL JOIN**:
   - Tách rõ `_MASTER_ONLY_TABLES` (`account_persona_profiles`, `document_templates`, `project_governance_policies`) và `_PROJECT_ROOT_TABLES` (15 bảng mới + `v3_rca_incidents` hợp nhất, gỡ khỏi `_PROJECT_NO_BRANCH_TABLES` & `_TENANT_COMMON_STATEMENTS`).
   - Nâng cấp `document_versions` với `UNIQUE(project_id, source_id, branch, doc_key, version)`, quote-aware `translate_query()`, và PG view đặt cột mới sau `resolved_tier` kèm `b.source_id = r.source_id`.
3. **Ranh giới Phụ thuộc Không chu trình & Auto-Mount Router**:
   - Khóa `AuditHook`, `LearnedRulesProvider`, `UATStatusProvider` tại `graphify_engine/v31_contracts.py` và `TrackerBridgePlugin` tại `plugins/base.py` trong `TASK-V31-02`.
   - `TASK-V31-06` sở hữu duy nhất `server/api.py` với cơ chế `_include_optional_v31_routers(app)` nạp động 5 router mới (`docs_governance`, `ba`, `qa_uat`, `learning`, `portal`) để không tác vụ song song nào chạm trùng `api.py`.
4. **Kiến trúc Frontend Modular SPA (No Node Bundler)**:
   - Tách toàn bộ UI mới vào `server/static/modules/*.js` qua cầu nối `window.PBWorkbench` (`workbench_bridge.js`) + `<script type="module">`, vendored `DOMPurify`, Vis.js DOM-node tooltips, và session cookie `HttpOnly; SameSite=Lax`.
5. **Điều phối Dual-Channel `HYBRID_60_DESKTOP`**:
   - Tối đa 1 tác vụ Channel A (`gemini-desktop-app`, `$0.00` AGY API) trong mỗi `parallel_group` (9 tác vụ nặng trên 7 `parallel_group` + tuần tự); Channel B chạy `gemini-4-hydrogen` (`<=3` tệp, 12 tác vụ), `gemini-4-neon` (`T08`, 5 tệp), và khóa `gemini-4-carbon` cho bảo mật (`TASK-V31-06`, `TASK-V31-24`).

---

## Danh mục Sóng Triển khai & Cột mốc (Task Index)

> Chi tiết Acceptance Criteria, Verification commands, Dependencies và Disjoint Files của từng tác vụ xem tại [`tasks/todo.md`](file:///Users/macbbook/SourceCodes/Project-Brain/tasks/todo.md).

### Wave 1: Enterprise DMS v2 Core, Governance & Document Hub UI (`M1`, `M2`, `M3`)
- [ ] `TASK-V31-01` *(SEQ-DB)*: Migration `014`, `core/db.py`, `tenant_manager.py`, `pyproject.toml`
- [ ] `TASK-V31-02` *(SEQ-CTR)*: `v31_contracts.py`, `plugins/base.py`, `server/security_guards.py`
- [ ] `TASK-V31-03` *(PG: `WAVE1-ENGINES`)*: `M1` Core Engine (`doc_versioning.py`)
- [ ] `TASK-V31-04` *(PG: `WAVE1-ENGINES`)*: `M2` Governance Engine (`doc_governance.py`)
- [ ] `TASK-V31-05` *(PG: `WAVE1-ENGINES`)*: Graph Promotion Hook, `kb_linker.py` & safe `.xlsx` (`store.py`, `kb_linker.py`, `doc_synthesizer.py`)
- [ ] **Checkpoint `CP-1`**: Migration `014` SQLite+PG DDL + `WAVE1-ENGINES` + **228+ baseline regression**
- [ ] `TASK-V31-06` *(SEQ-SEC-IAM, Carbon)*: Security & IAM Gate (`server/api.py`, `routes/auth.py`)
- [ ] `TASK-V31-07` *(PG: `WAVE1-API-UI`)*: DMS & Governance REST Routes (`sources.py`, `docs_governance.py`, `graphify.py`)
- [ ] `TASK-V31-08` *(PG: `WAVE1-API-UI`, Neon)*: SPA ES Module Bridge (`dompurify`, `workbench_bridge.js`, `persona_nav.js`, `index.html`, `app.js`)
- [ ] `TASK-V31-09` *(SEQ-DOCHUB)*: `M3` Document Hub & Diff Viewer UI (`doc_hub.js`, `doc_diff_viewer.js`, `style.css`)
- [ ] **Checkpoint `CP-2`**: Wave 1 Sign-Off (`AC-DMS-01..09`, `AC-SEC-01..06` nền tảng, 228+ baseline)

### Wave 2: BA/RTM, QC/UAT & M8 AI Self-Learning (`M4`, `M5`, `M8`)
- [ ] `TASK-V31-10` *(PG: `WAVE2-ENGINES`)*: `M4` BA Requirements, Re-anchor & Impact Engine (`ba_rtm.py`)
- [ ] `TASK-V31-11` *(PG: `WAVE2-ENGINES`)*: `M5` QC/UAT Engine, RCA Unification & `defusedxml` (`qc_uat.py`, `brain_consumer_plugins.py`, `etl_and_flow_plugins.py`)
- [ ] `TASK-V31-12` *(PG: `WAVE2-ENGINES`)*: `M8` AI Self-Learning Engine & HSG Quarantine (`learning_engine.py`, `memory/hsg.py`)
- [ ] `TASK-V31-13` *(PG: `WAVE2-ENGINES`)*: 5 `TrackerBridgePlugin` Adapters & Webhook Sync-Back (`tracker_bridges.py`, `builtins/__init__.py`, `plugins_v3.py`)
- [ ] **Checkpoint `CP-3`**: Wave 2 Engines & Trackers Green
- [ ] `TASK-V31-14` *(PG: `WAVE2-APIS`)*: `M4` BA REST Routes (`routes/ba.py`)
- [ ] `TASK-V31-15` *(PG: `WAVE2-APIS`)*: `M5` QC/UAT & RCA REST Routes (`routes/qa_uat.py`)
- [ ] `TASK-V31-16` *(PG: `WAVE2-APIS`)*: `M8` Learning Routes & AI Prompt Nonce Injection (`routes/learning.py`, `ai/runtime_settings.py`)
- [ ] `TASK-V31-17` *(PG: `WAVE2-UI`)*: `M4` BA Workspace, RTM & Spec Studio UI (`ba_workspace.js`, `ba_rtm.js`, `spec_studio.js`)
- [ ] `TASK-V31-18` *(PG: `WAVE2-UI`)*: `M5` QC Workbench, UAT & RCA UI (`qc_workbench.js`, `qc_uat.js`, `qc_rca.js`)
- [ ] `TASK-V31-19` *(PG: `WAVE2-UI`)*: `M8` Learning Hub & Inline Feedback Widget UI (`learning_hub.js`, `feedback_widget.js`)
- [ ] **Checkpoint `CP-4`**: Wave 2 Sign-Off (`AC-BA-01..04`, `AC-QC-01..04`, `AC-LEARN-01..05`)

### Wave 3: PM Release Intelligence, Client Portal, MCP/CLI & Release Gate (`M6`, `M7`)
- [ ] `TASK-V31-20` *(PG: `WAVE3-BACKEND`)*: `M6` PM Release Hub, Waivers & Jailed KB Exports (`pm_release.py`, `routes/pm.py`, `routes/kb.py`)
- [ ] `TASK-V31-21` *(PG: `WAVE3-BACKEND`)*: `M7` Client Portal API & Conditional Q1 Auto-Seed (`routes/portal.py`, `master_topology.py`, `hub_bootstrap.py`)
- [ ] `TASK-V31-22` *(PG: `WAVE3-PARITY-UI`)*: MCP (9 new + 2 updated) & CLI (10 commands) Parity (`ai/mcp.py`, `main.py`)
- [ ] `TASK-V31-23` *(PG: `WAVE3-PARITY-UI`)*: `M6`/`M7` UI, i18n (`en`/`vi`/`ja`) & Final SPA Wiring (`pm_release_hub.js`, `client_portal.js`, `i18n.js`, `index.html`, `app.js`)
- [ ] `TASK-V31-24` *(SEQ-VERIFY, Carbon)*: Full Security Attack Suite, Multi-DB & 35-AC E2E Verification (`test_security_dms_v2.py`, `test_e2e_v31_suite.py`)
- [ ] **Checkpoint `CP-5`**: Final `v3.1.0` Release Gate (`35/35` ACs + `228+` Baseline Regression)

---

## Rủi ro & Giảm thiểu Tóm tắt (Key Risks & Mitigations)

| Rủi ro | Mức độ | Biện pháp Giảm thiểu |
| :--- | :---: | :--- |
| Q1 Mandatory Approval làm gãy `228+` baseline tests không auth | **High** | Áp dụng Backward Compatibility Guard (`PB_REQUIRE_REST_AUTH` / `PB_REQUIRE_DOC_APPROVAL` / `auth_method == "session"` / explicit policy); kiểm chứng hồi quy từ `CP-1`. |
| Drop overlay schema trước khi promote tài liệu nhánh con | **Critical** | Chạy `promote_branch_documents()` trước `promote_branch_to_root()` kèm `dry_run` và compensating rollback nguyên tử. |
| Lộ quy tắc `internal` của `M8` sang `client_summary` hoặc HSG | **Critical** | Lọc `memories.meta` ngay trong `hsg_query()`, ép `visibility_filter='client_visible'` theo đối tượng nhận, chạy đủ 3 bước Full HSG Purge. |
| Đụng độ tệp `server/api.py` giữa các wave song song | **High** | `TASK-V31-06` nạp động 5 router mới qua `_include_optional_v31_routers()`; không tác vụ song song nào chạm `api.py`. |

---

## Câu hỏi Mở (Open Questions)

- *Không còn câu hỏi mở (`0 open questions`) — toàn bộ `Q1..Q5` đã khóa tại Spec `v1.3` và sẵn sàng chuyển sang Stage 3 (`/pb-build`).*
