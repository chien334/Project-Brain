# Đặc tả Kỹ thuật: Quản lý Phiên bản Tài liệu v2 (DMS) & Bộ Công cụ Chuyên biệt cho PM, BA, QC và Stakeholders

> **Specification ID**: `SPEC-DOC-VER-STAKEHOLDER-01`  
> **Revision**: `v1.4 — APPROVED FOR ARCHITECTURE & IMPLEMENTATION (Stage 2 + Module M9: doc-acl-working-sets)`  
> **Target Release**: Project-Brain `v3.1.0`  
> **Baseline Audited**: Project-Brain `v3.0` (`pyproject.toml` v`1.4.0`, 13 SQL migrations `001..013`, 26 Microkernel Plugins, Multi-Source Hub `proj@source:branch`, 228+ baseline tests)  
> **Status**: `APPROVED FOR ARCHITECTURE & IMPLEMENTATION (Stage 2 — All Decisions Q1..Q5 Locked)`  
> **Author**: Product & Specification Specialist (`spec-engineer`)  
> **Workspace Root**: `/Users/macbbook/SourceCodes/Project-Brain`  
> **Artifact Path**: `docs/specs/doc-versioning-and-stakeholder-suite.spec.md`

---

## 1. Phase 0: Capability Map & Build Order

Theo chuẩn `spec-driven-development` (Phase 0), toàn bộ sáng kiến `v3.1.0` (trọn bộ 3 Waves đã chốt theo Q5) được phân rã thành **8 module ổn định** (kebab-case) với đồ thị phụ thuộc **100% một chiều (strictly acyclic DAG)**; các giao thức lõi (`AuditHook`, `TrackerBridgePlugin` ABC, `UATStatusProvider`, và `LearnedRulesProvider`) nằm ở ranh giới module cung cấp để loại bỏ mọi chu trình ngầm:

| Module ID | Trách nhiệm chính (Responsibility) | Phụ thuộc vào (Depends on) |
| :--- | :--- | :--- |
| `doc-versioning-core` | Lõi DMS & Hợp đồng nền: đọc Markdown/units (phân trang), tải bản gốc/MD/DOCX (kèm cover page + revision table; blob lưu cục bộ trên server theo Q2), diff kèm nội dung & unified line diff (có `source_id`), rollback không phá hủy (`vK -> vN+1`), upload hàng loạt (`upload-batch`/CLI `sync-docs`), tìm kiếm lịch sử (`search-history`), sửa metadata/soft-delete/restore, `promote_branch_documents` (chạy trước khi xóa overlay schema), `master_shared_doc_bindings.resolution_mode`, giao thức `AuditHook`, `LearnedRulesProvider` protocol/hook (tiêm quy tắc tự học vào RAG/Copilot/Oracle/Diff-to-Tests mà không tạo chu trình), `TrackerBridgePlugin` ABC + built-in adapters (`plugins/base.py`, `tracker_bridges.py`), đồng bộ MCP & CLI. | — |
| `doc-governance-workflow` | Vòng đời phê duyệt tài liệu bắt buộc (`(status, approval_status)` state matrix + `project_governance_policies` khóa mặc định `require_doc_approval=true` theo Q1), `document_reviews`, `document_comments` (`visibility: internal \| client_visible`), `document_baselines` + `compare` CR Delta Report, bảng kiểm toán nối băm bất biến `governance_audit_logs` (triển khai `AuditHook`), `document_templates` (Master DB hỗ trợ `__global__`), `GET /notifications/feed`. | `doc-versioning-core` |
| `doc-hub-ui` | Giao diện Web SPA chuyên dụng **Document Hub** (`/app/docs`) xây trên `modules/workbench_bridge.js`: cây thư mục theo `scope`/`doc_role`/`source_id`, bảng phiên bản & thùng rác Archived/Restore, trình xem Markdown an toàn XSS (`DOMPurify`/allowlisted AST), side-by-side/unified Diff Viewer (chọn chéo branch/source), Upload New Version (prefill `doc_key`/`base_version`/`change_summary`), Pinning Selector, Rollback/Approve/Comment/Baseline, và tải xuống trực tiếp. | `doc-versioning-core`, `doc-governance-workflow` |
| `ba-requirements-rtm` | Sổ đăng ký Yêu cầu & Gherkin AC (`requirements`, `requirement_revisions`, `requirement_links`) neo theo `(doc_key, doc_version, unit_index, unit_sha256)` có luồng **Re-anchor / Migrate Links**, **Document Version Impact Analysis** (`analyze_document_version_impact` gồm structural OpenAPI breaking-change + `tenant_manager.analyze_cross_source_impact()`), Ma trận **RTM** tương tác (nhận `UATStatusProvider` tùy chọn, lọc orphan/untested/drifted, xuất `.xlsx` chống formula injection), và **BA Spec Studio Copilot** (8+ loại tài liệu + Save-as-Versioned-Doc). | `doc-versioning-core`, `doc-governance-workflow` |
| `qc-workbench-uat` | Bàn làm việc **QC / QA Workbench** (`/app/qa/*`): giao diện trực quan cho toàn bộ backend v3.0 (ETL Importer, Vis.js Flow Graph với DOM-node tooltips, AI Test Oracle Judge), **Spec-Diff-to-Testcase Generator**, quản lý chu kỳ **UAT & Regression** (`uat_cycles`, `uat_executions` có `priority`, `retest_count`, `retest_ready`, `fix_commit_sha`, `clone` chu kỳ, hỗ trợ cả QC Sign-off và Client UAT Sign-off theo Q3) cung cấp `UATStatusProvider` cho RTM, và RCA Triage Board hợp nhất `v3_rca_incidents` trên `_PROJECT_ROOT_TABLES` tích hợp `TrackerBridgePlugin`. | `doc-versioning-core`, `doc-governance-workflow`, `ba-requirements-rtm` |
| `ai-feedback-learning` *(M8 — Mới)* | **Bộ Tự học từ Góp ý & Truy vết Trách nhiệm (Self-Learning Feedback & Accountability Engine)**: sổ góp ý bất biến `ai_feedback_records` (gắn định danh xác thực người góp ý, persona, chủ sở hữu chịu trách nhiệm), hàng đợi phê duyệt chống đầu độc tri thức (buộc duyệt + phát hiện xung đột/supersede), kho quy tắc đã học `learned_knowledge_rules` (nhúng kép vào HSG `reflective` + negative salience decay), triển khai `LearnedRulesProvider` trích dẫn bắt buộc nguồn góp ý trên mọi câu trả lời AI, đo hiệu quả `learned_rule_applications` + tự động `needs_revalidation` + `revoke` tức thì, giao diện `/app/learning` và widget góp ý nội tuyến. | `doc-versioning-core`, `doc-governance-workflow` |
| `pm-release-intelligence` | **PM Hub** (`/app/pm/*`): **Release Readiness Gate** phân tầng `P0..P3` & `blocked_pct` + hiển thị cả QC Sign-off & Client UAT Sign-off + xu hướng `previous_release_tag` + **Governed Release Waivers** (`release_waivers`), **Auto Release Notes & Changelog Generator** (hỗ trợ `client_summary`), Risk & Drift Radar (tích hợp cảnh báo chất lượng AI/tài liệu lỗi thời từ `M8`, gắn Risk Owner), Office Export Center (`/kb/exports/list` & `/kb/exports/download`), và cấu hình `TrackerBridgePlugin`. | `doc-governance-workflow`, `ba-requirements-rtm`, `qc-workbench-uat`, `ai-feedback-learning` |
| `stakeholder-role-portal` | Mở rộng RBAC theo **Persona** (`developer`, `pm`, `ba`, `qc`, `tech_lead`, `client`) tương thích ngược với `admin`/`collaborator`/`reader`, bảng Master `account_persona_profiles`, bảo mật default-deny `portal:only` kèm `_CLIENT_ALLOWED_WRITE_PATTERNS` (Q3: cho phép `client` bình luận `client_visible`, gửi feedback, và bấm Client UAT Sign-off), **Tech Lead ADR/Contract Approval Queue**, **Client/Executive Portal** (`/app/portal` + `release-pack.zip`), và gắn inline feedback widget của `M8` lên mọi workspace. | `doc-hub-ui`, `pm-release-intelligence`, `ai-feedback-learning` |
| `doc-acl-working-sets` *(M9 — Mới)* | **Phân quyền Cấp Tài liệu (Document-Level ACL), Triage Khám phá Nhanh & Bộ Tài liệu Tập trung (Scoped Working Sets)**: Phễu lọc 3 tầng (`1,000` tài liệu dự án → `100` tài liệu người dùng được phép xem theo ACL `document_access_rules` với quy tắc `deny`-overrides & `project_governance_policies.enforce_doc_acl` → `10` tài liệu tập trung trong `document_working_sets` / `document_working_set_items` qua triage metadata siêu nhanh), đảm bảo bất biến bảo mật `effective_doc_keys = requested ∩ authorized` xuyên suốt RAG, Hybrid Query, Copilot, DMS, MCP & CLI. | `doc-versioning-core`, `doc-governance-workflow` |

### Thứ tự triển khai (Build Order — Strictly Acyclic DAG, 3 Waves)

```mermaid
flowchart LR
    subgraph W1 ["Wave 1: Enterprise DMS Foundation"]
        M1["M1: doc-versioning-core"]
        M2["M2: doc-governance-workflow"]
        M3["M3: doc-hub-ui"]
    end

    subgraph W2 ["Wave 2: BA, QC & Self-Learning Engines"]
        M4["M4: ba-requirements-rtm"]
        M5["M5: qc-workbench-uat"]
        M8["M8: ai-feedback-learning"]
    end

    subgraph W3 ["Wave 3: PM Intelligence & Role Portal"]
        M6["M6: pm-release-intelligence"]
        M7["M7: stakeholder-role-portal"]
    end

    M1 --> M2
    M1 --> M3
    M2 --> M3
    M1 --> M4
    M2 --> M4
    M1 --> M5
    M2 --> M5
    M4 --> M5
    M1 --> M8
    M2 --> M8
    M2 --> M6
    M4 --> M6
    M5 --> M6
    M8 --> M6
    M3 --> M7
    M6 --> M7
    M8 --> M7
```

**Thứ tự thực thi chuẩn (3 Waves)**:
- **Wave 1**: `doc-versioning-core` → `doc-governance-workflow` → `doc-hub-ui`
- **Wave 2**: (`ba-requirements-rtm` → `qc-workbench-uat`) ∥ `ai-feedback-learning`
- **Wave 3**: `pm-release-intelligence` → `stakeholder-role-portal`

---

## 2. Executive Summary & Target Architecture

### 2.1 Mục tiêu bản nâng cấp `v3.1.0`

Project-Brain đã sở hữu nền tảng kỹ thuật mạnh (unit-SHA256 Pre-OCR & Zero-Embed cloning trong `doc_versioning.py`, Graphify Code-Doc KB, Multi-Source Hub `proj@source:branch`, 26 Microkernel Plugins v3.0). Bản `v3.1.0` bắc cầu khoảng trống từ **engine lưu trữ mức thấp** lên **Enterprise DMS & Role-Based Stakeholder Platform**:
1. **Enterprise DMS v2**: Đọc/tải phiên bản, diff trực quan từng dòng (có `source_id`), rollback không phá hủy, phê duyệt tài liệu không làm rò rỉ bản nháp (`draft`) vào RAG/GraphStore sống, bình luận tách biệt nội bộ/khách hàng, đóng băng Release Baseline & so sánh CR Delta, kiểm toán nối băm bất biến, và promote tài liệu nguyên tử trước khi dọn nhánh con.
2. **Không gian làm việc chuyên biệt theo vai trò (PM, BA, QC, Tech Lead, Client/Executive)**: Biến các API v3.0 và tri thức Graphify thành giao diện tương tác sạch đẹp (không còn `<pre>` JSON thô), khép kín vòng lặp `Spec -> Requirements/RTM -> Code/Contracts -> QC Diff-to-Test/UAT -> RCA/Tracker -> PM Release Gate & Waiver -> Client Sign-Off & Release Pack`.
3. **Tự học từ Góp ý & Truy vết Trách nhiệm (`M8: ai-feedback-learning`)**: Mọi góp ý của người dùng (hoặc sửa lỗi khi AI trả lời sai) đều được ghi nhận vĩnh viễn gắn với định danh xác thực (`Ai góp ý / Ai duyệt / Ai chịu trách nhiệm?`), đi qua quy trình phê duyệt bắt buộc chống đầu độc tri thức, rồi nạp vào bộ nhớ hiệu chỉnh (`learned_knowledge_rules` + HSG `reflective`) để các lần trả lời sau chính xác hơn và luôn trích dẫn rõ nguồn gốc góp ý.

### 2.2 Kiến trúc Mục tiêu (Target Architecture)

```mermaid
flowchart TD
    subgraph Personas ["Tang Nguoi dung & Vai tro (Role-Based Workspaces)"]
        U_PM["PM / Delivery Lead"]
        U_BA["Business Analyst (BA)"]
        U_QC["QC / QA Engineer"]
        U_TL["Tech Lead / Architect"]
        U_CL["Client / Executive (portal:only + Comment/UAT Signoff)"]
        U_DEV["Developer / AI Coding Agent (MCP & CLI)"]
    end

    subgraph WebUI ["Web SPA Vanilla ES Modules + Vis.js (static/modules/workbench_bridge.js)"]
        UI_DocHub["Document Hub (/app/docs)"]
        UI_BA["BA Requirements & RTM (/app/ba/*)"]
        UI_QC["QC Workbench, UAT & RCA (/app/qa/*)"]
        UI_PM["PM Release Gate & Waivers (/app/pm/*)"]
        UI_Learn["Feedback & Self-Learning Hub (/app/learning + Inline Widget)"]
        UI_Portal["Client & Executive Portal (/app/portal)"]
        UI_Auth["Persona Switcher & HttpOnly Session"]
    end

    subgraph Security ["Security & RBAC Boundary (REST + MCP Middleware)"]
        Sec_Auth["Role + Persona Capability + Project Scope + _CLIENT_ALLOWED_WRITE_PATTERNS"]
        Sec_Guard["Path Jail, Magic-Byte/ZIP Limits, SSRF Guard, HMAC Webhooks"]
    end

    subgraph API ["FastAPI Backend, FastMCP & CLI"]
        R_Docs["/sources/documents/* & /dms/*"]
        R_BA["/ba/* & /pm/generate-doc"]
        R_QC["/qa/* & /v3/*"]
        R_Learn["/learning/* (Feedback, Rules, Attribution & LearnedRulesProvider)"]
        R_PM["/pm/release-readiness & /kb/exports/*"]
        R_Portal["/portal/release-pack.zip, /portal/uat/.../client-signoff & /notifications/feed"]
        MCP_CLI["FastMCP Tools (ai/mcp.py) & CLI (main.py)"]
    end

    subgraph Storage ["3-Tier Multi-DB Storage (SQLite & PostgreSQL)"]
        DB_Master["Master DB: mcp_accounts, account_persona_profiles, document_templates, project_governance_policies, master_shared_doc_bindings"]
        DB_ProjRoot["Project Root Schema: reviews, comments, baselines, governance_audit_logs, requirements, uat, waivers, v3_rca_incidents, ai_feedback_records, learned_knowledge_rules, learned_rule_applications"]
        DB_Branch["Tenant/Branch Schema: document_versions, document_units, memories (incl. reflective learned rules), vectors, graph overlay"]
    end

    U_PM --> UI_PM
    U_BA --> UI_BA
    U_QC --> UI_QC
    U_TL --> UI_DocHub
    U_CL --> UI_Portal
    U_DEV --> MCP_CLI

    UI_DocHub --> Sec_Auth
    UI_BA --> Sec_Auth
    UI_QC --> Sec_Auth
    UI_PM --> Sec_Auth
    UI_Learn --> Sec_Auth
    UI_Portal --> Sec_Auth
    UI_Auth --> Sec_Auth
    MCP_CLI --> Sec_Auth

    Sec_Auth --> Sec_Guard
    Sec_Guard --> R_Docs
    Sec_Guard --> R_BA
    Sec_Guard --> R_QC
    Sec_Guard --> R_Learn
    Sec_Guard --> R_PM
    Sec_Guard --> R_Portal

    R_Docs --> DB_Branch
    R_Docs --> DB_ProjRoot
    R_Docs --> DB_Master
    R_BA --> DB_ProjRoot
    R_QC --> DB_ProjRoot
    R_Learn --> DB_ProjRoot
    R_Learn --> DB_Branch
    R_PM --> DB_ProjRoot
    R_Portal --> DB_ProjRoot
    R_Portal --> DB_Branch
    Sec_Auth --> DB_Master
```

---

## 3. Current Codebase Inspection Findings & Gap Matrix

### 3.1 Bảng Kiểm tra Hiện trạng Mã nguồn (Verified Codebase Inspection)

| Tệp đã kiểm tra | Thực trạng Triển khai Hiện tại | Giới hạn / Điểm rủi ro đã xác minh |
| :--- | :--- | :--- |
| [`pyproject.toml`](file:///Users/macbbook/SourceCodes/Project-Brain/pyproject.toml#L5-L38) | `projectbrain` v`1.4.0`; FastAPI, Uvicorn, Pydantic, `psycopg2-binary`, `mcp`, `httpx`, `openpyxl`, `python-docx`, `pdfplumber`, `python-pptx`, `networkx`, `graphifyy`. | Cần thêm `defusedxml` (hoặc cấu hình XML parser an toàn chống XXE) cho ETL TestRail XML; ngoài ra đủ thư viện cho `v3.1.0`. |
| [`009_document_versioning.sql`](file:///Users/macbbook/SourceCodes/Project-Brain/src/projectbrain/migrations/009_document_versioning.sql#L1-L35), [`core/db.py`](file:///Users/macbbook/SourceCodes/Project-Brain/src/projectbrain/core/db.py#L29-L60) & [`tenant_manager.py`](file:///Users/macbbook/SourceCodes/Project-Brain/src/projectbrain/core/tenant_manager.py#L369-L1190) | `document_versions` có `UNIQUE(project_id, branch, doc_key, version)` thiếu `source_id`; Multi-DB tách `_MASTER_ONLY_TABLES`, `_PROJECT_ROOT_TABLES`, `_PROJECT_NO_BRANCH_TABLES`; PG tạo view qua `_create_pg_views_for_branch` (`#L1178`). | Thiếu `source_id` trong `UNIQUE` gây đụng độ `__default__` vs `__shared__` trong `pb_root`; PG `CREATE OR REPLACE VIEW` sẽ vỡ nếu chèn cột trước `resolved_tier`; migration `014` chỉ chạy trên Master DB nếu không cập nhật `_TENANT_COMMON_STATEMENTS` (`#L369`) & `_ROOT_ONLY_STATEMENTS` (`#L671`). |
| [`doc_versioning.py`](file:///Users/macbbook/SourceCodes/Project-Brain/src/projectbrain/graphify_engine/doc_versioning.py#L1320-L1894) | Có `ingest_document_versioned`, `list_documents`, `list_document_versions`, `diff_document_versions`; dòng `#L1327` dùng `INSERT OR REPLACE INTO document_versions(...)`. | `INSERT OR REPLACE` không tương thích PG khi thêm bảng mới; `diff_document_versions` thiếu nội dung/unified diff; thiếu content/download/rollback/archive/promote; chưa lọc `source_id` ở mọi truy vấn. |
| [`routes/sources.py`](file:///Users/macbbook/SourceCodes/Project-Brain/src/projectbrain/server/routes/sources.py#L437-L517) & [`ai/mcp.py`](file:///Users/macbbook/SourceCodes/Project-Brain/src/projectbrain/ai/mcp.py#L2394-L2522) | REST `/versions`, `/diff` và 2 MCP tools tương ứng không nhận `source_id`; `ai/mcp.py` chỉ chạy cross-source impact inline (chưa tách hàm trong `tenant_manager.py`). | Bỏ sót `source_id`; thiếu `/content`, `/download`, `/rollback`, `/impact`, `PATCH`/`DELETE`, `upload-batch`, `search-history`; thiếu 6 MCP tools mới. |
| [`graphify_engine/store.py`](file:///Users/macbbook/SourceCodes/Project-Brain/src/projectbrain/graphify_engine/store.py#L2344-L2450) & [`routes/graphify.py`](file:///Users/macbbook/SourceCodes/Project-Brain/src/projectbrain/server/routes/graphify.py#L524-L541) | `promote_branch_to_root()` hợp nhất graph và xóa ngay overlay schema/SQLite nhánh con. | Không promote tài liệu; nếu gọi promote tài liệu **sau** `promote_branch_to_root()` thì schema nhánh con đã bị xóa mất! |
| [`server/api.py`](file:///Users/macbbook/SourceCodes/Project-Brain/src/projectbrain/server/api.py#L22-L103) & [`server/api.py`](file:///Users/macbbook/SourceCodes/Project-Brain/src/projectbrain/server/api.py#L814-L840) | Middleware miễn xác thực cho `path.startswith("/docs/")` (`#L832`) để phục vụ Swagger UI; RBAC 3 cấp (`reader`, `collaborator`, `admin`). | **Lỗ hổng Critical nếu gắn API dưới `/docs/*`**: sẽ bị bỏ qua toàn bộ auth middleware! Cần đặt API DMS dưới `/dms/*` và thu hẹp miễn trừ `#L832`. |
| [`routes/pm.py`](file:///Users/macbbook/SourceCodes/Project-Brain/src/projectbrain/server/routes/pm.py#L37-L274), [`routes/kb.py`](file:///Users/macbbook/SourceCodes/Project-Brain/src/projectbrain/server/routes/kb.py#L208-L250) & [`routes/plugins_v3.py`](file:///Users/macbbook/SourceCodes/Project-Brain/src/projectbrain/server/routes/plugins_v3.py#L708-L1196) | `PMDocRequest` chỉ hỗ trợ 4 `doc_type` tạm thời; `/kb/export` không có API download; `/v3/etl/ingest`, `/v3/flow-graph`, `/v3/oracle/context` chưa có Web UI; `v3_rca_incidents` nằm rải rác. | Cần mở rộng `PMDocRequest` giữ tương thích ngược; thêm `/kb/exports/list` & `/download` cách ly theo project; hợp nhất `v3_rca_incidents` vào `_PROJECT_ROOT_TABLES`. |
| [`static/index.html`](file:///Users/macbbook/SourceCodes/Project-Brain/src/projectbrain/server/static/index.html#L274-L352), [`static/app.js`](file:///Users/macbbook/SourceCodes/Project-Brain/src/projectbrain/server/static/app.js#L698) & [`static/app.js`](file:///Users/macbbook/SourceCodes/Project-Brain/src/projectbrain/server/static/app.js#L8273) | Vanilla SPA (15 view, `app.js` 8.317 dòng) có `normalizePathname` (`#L698`) và `escapeHTML` (`#L8273`); chưa có Document Hub; `app.js` chưa gọi `/diff`; `localStorage` giữ token. | Phải tách ES modules qua `modules/workbench_bridge.js` + `<script type="module" src="/static/app.js">`, dùng `HttpOnly` cookie session và `DOMPurify`/allowlisted Markdown renderer. |

### 3.2 Ma trận Khoảng trống (Gap Matrix `GAP-01` .. `GAP-15`)

| Gap ID | Nhóm | Tóm tắt khoảng trống | Mức độ | Module đích |
| :--- | :--- | :--- | :--- | :--- |
| **`GAP-01`** | DMS UI | Chưa có Document Hub UI chuyên dụng, Upload New Version prefill, Upload Batch, Trash/Restore, Pinning Selector. | **Critical** | `doc-hub-ui` |
| **`GAP-02`** | DMS API | Thiếu `/content` (phân trang), `/download` (original/md/docx kèm cover+revision table), `/search-history`. | **Critical** | `doc-versioning-core` |
| **`GAP-03`** | DMS Diff | Thiếu `markdown_text`/unified diff/AI summary trong `/diff`; bỏ sót `source_id` ở REST/MCP; `app.js` chưa gọi `/diff`. | **Critical** | `doc-versioning-core`, `doc-hub-ui` |
| **`GAP-04`** | DMS Ops | Thiếu Rollback không phá hủy, Soft-Delete/Archive/Restore, `PATCH` metadata, version immutability & optimistic lock. | **High** | `doc-versioning-core` |
| **`GAP-05`** | DMS Gov | Thiếu Lifecycle phê duyệt bắt buộc (không rò rỉ draft vào RAG), Reviews, Comments (`internal`/`client_visible`), Baselines + CR Compare, hash-chained `governance_audit_logs`, Templates. | **Critical** | `doc-governance-workflow` |
| **`GAP-06`** | Branching | `promote_branch_to_root()` bỏ quên tài liệu & requirements nhánh con và xóa schema nhánh con trước khi sao chép. | **Critical** | `doc-versioning-core` |
| **`GAP-07`** | Impact | Thiếu phân tích tác động theo phiên bản tài liệu (`v1 -> v2` → Requirements, Code, OpenAPI breaking changes, Cross-Source, Test DAG). | **High** | `ba-requirements-rtm` |
| **`GAP-08`** | Authoring | PM Copilot không lưu được phiên bản `__shared__`; thiếu Templates Registry; `/kb/export` không có nút UI/download. | **High** | `doc-governance-workflow`, `ba-requirements-rtm`, `pm-release-intelligence` |
| **`GAP-09`** | IAM/Sec | Thiếu Persona RBAC, bảo vệ default-deny `portal:only` trên REST & MCP (kèm whitelist comment/feedback/sign-off cho `client`), chống XSS/SSRF/ZIP-bomb/CSV-formula, và UI không còn raw `<pre>` JSON. | **Critical** | `stakeholder-role-portal` |
| **`GAP-10`** | PM Suite | Thiếu Release Readiness Gate (`P0..P3` + Waivers + Trend + Client Sign-off), Auto Release Notes (`client_summary`), Risk Radar, và `TrackerBridgePlugin`. | **High** | `pm-release-intelligence` |
| **`GAP-11`** | BA Suite | Thiếu Requirements & Gherkin AC Registry có `requirement_revisions` + Re-anchor, RTM tương tác xuất `.xlsx`, Spec Studio (8+ loại). | **Critical** | `ba-requirements-rtm` |
| **`GAP-12`** | QC Suite | Thiếu UI cho `/v3/etl/ingest`, `/v3/flow-graph`, `/v3/oracle/context`; thiếu Diff-to-Testcase, UAT/Regression Cycles (`clone` + `retest_ready` + QC/Client Sign-off), RCA Triage Board. | **Critical** | `qc-workbench-uat` |
| **`GAP-13`** | Leadership | Thiếu Tech Lead ADR/Contract Approval Queue (`supersedes_doc_keys`) và Client/Executive Portal (`/app/portal` + `release-pack.zip` + Client Sign-off). | **Medium** | `stakeholder-role-portal` |
| **`GAP-14`** | CLI & MCP | Thiếu lệnh CLI (`list-docs`, `doc-versions`, `doc-diff`, `doc-rollback`, `doc-export`, `sync-docs`, `release-readiness`, `feedback-list`, `learning-rules`, `learning-attribution`) & 9 MCP tools mới. | **High** | `doc-versioning-core`, `ba-requirements-rtm`, `qc-workbench-uat`, `pm-release-intelligence`, `ai-feedback-learning` |
| **`GAP-15`** | AI Learning & Accountability | Chưa có bộ tự học có kiểm duyệt từ góp ý người dùng khi AI trả lời sai hoặc nghiệp vụ thay đổi, và chưa có sổ truy vết rõ ràng *"vấn đề/quy tắc này do ai góp ý, ai phê duyệt và ai chịu trách nhiệm"*. | **Critical** | `ai-feedback-learning` |
| **`GAP-16`** | Document ACL & Scoped Retrieval | Khi dự án có quy mô lớn (~1,000+ tài liệu), chưa có cơ chế phân quyền chi tiết cấp tài liệu (`document_access_rules`), sàng lọc khám phá nhanh dựa trên metadata/tóm tắt, và khoanh vùng Working Set (~10 tài liệu trọng tâm) để tránh nhiễu ngữ cảnh AI và ngăn rò rỉ tài liệu ngoài phạm vi quyền hạn. | **Critical** | `doc-acl-working-sets` |

---

## 4. Deep-Dive Part A: Document Version Management v2 (Enterprise DMS)

### 4.1 Máy trạng thái Vòng đời Tài liệu & Bảng Ánh xạ Chính tắc `(status, approval_status)`

Để loại bỏ hoàn toàn mâu thuẫn giữa truy vấn cũ `WHERE status = 'active'` và vòng đời phê duyệt mới, mọi phiên bản tài liệu tuân theo **Bảng Ánh xạ Chính tắc** sau:

| Trạng thái nghiệp vụ (`lifecycle_state`) | `status` (Cột chỉ mục sống) | `approval_status` (Cột phê duyệt) | Có đánh chỉ mục RAG / GraphStore? | Khách hàng (`client`) thấy? |
| :--- | :--- | :--- | :---: | :---: |
| **Bản nháp (Draft)** | `draft` | `draft` | **KHÔNG** (cách ly tuyệt đối) | Không |
| **Đang chờ duyệt (In Review)** | `draft` | `in_review` | **KHÔNG** | Không |
| **Yêu cầu chỉnh sửa (Changes Requested)** | `draft` | `changes_requested` | **KHÔNG** | Không |
| **Bị từ chối (Rejected)** | `draft` | `rejected` | **KHÔNG** | Không |
| **Đã duyệt, chờ xuất bản (Approved)** | `approved` | `approved` | **KHÔNG** (chờ lệnh `publish`) | Không |
| **Đang hiệu lực — Qua duyệt (Published Active)** | `active` | `approved` | **CÓ** | **CÓ** |
| **Đang hiệu lực — Upload trực tiếp (Legacy Active)** | `active` | `auto_approved` | **CÓ** | **CÓ** |
| **Đã thay thế bởi bản mới (Superseded)** | `superseded` | *(giữ nguyên)* | **KHÔNG** (chỉ giữ `document_units`) | Không |
| **Lỗi thời (Deprecated)** | `deprecated` | *(giữ nguyên)* | Có *(gắn cờ cảnh báo)* | Không |
| **Đã lưu trữ (Archived / Soft-deleted)** | `archived` | *(giữ nguyên)* | **KHÔNG** (đã xóa vectors & graph nodes) | Không |

```mermaid
stateDiagram-v2
    [*] --> draft : Upload / Copilot Save (draft=true or require_doc_approval=true)
    [*] --> active : Legacy Direct Upload (require_doc_approval=false)
    draft --> in_review : Submit for Review (status=draft, approval_status=in_review)
    in_review --> draft : Request Changes (status=draft, approval_status=changes_requested)
    in_review --> draft : Reject (status=draft, approval_status=rejected)
    in_review --> approved : Approve (status=approved, approval_status=approved)
    approved --> active : Publish / Activate (index RAG + Graph, supersede prior active)
    active --> superseded : Newer Version Activated or Rollback Spawns vN+1
    active --> deprecated : Mark Deprecated (PM / Admin)
    active --> archived : Archive Active Version (purge vectors + graph nodes)
    superseded --> draft : Rollback Clones vK into New vN+1 (draft if approval required)
    superseded --> active : Rollback Clones vK into New vN+1 (active if direct)
    deprecated --> archived : Archive (purge vectors + graph nodes)
    draft --> archived : Discard / Archive
    superseded --> archived : Archive Old Version
    archived --> draft : Restore to Draft (Admin / PM, stays unindexed until Publish)
```

#### Quy tắc Bảo vệ Vòng đời (Lifecycle & Concurrency Guards)
1. **Cách ly bản nháp (No Draft Leakage)**: Khi upload hoặc rollback với `status='draft'`, hệ thống **chỉ** lưu `document_versions` + `document_units` (và `raw_blob_path`), **trì hoãn** việc ghi `memories`/`vector_store` và `GraphStore.sync_branch_delta` cho đến thao tác `Publish` (`approved -> active`). Khi chuyển sang `archived`, bắt buộc xóa active vectors & graph nodes của phiên bản đó; khi `restore` về `draft`, chỉ mục RAG vẫn sạch cho đến khi `Publish` lại.
2. **Bảo vệ Baseline đã đóng băng**: Mọi yêu cầu `archive`/`delete` trên `(doc_key, version)` đang được ghim trong một `document_baselines` có `status IN ('frozen', 'released')` bắt buộc trả về **`409 Conflict`**.
3. **Bất biến phiên bản & Khóa đồng thời (Strict Immutability & Optimistic Locking)**:
   - Dùng khóa đồng thời theo khóa `(project_id, source_id, branch, doc_key)` khi tạo phiên bản mới hoặc chuyển trạng thái.
   - Nếu client chỉ định tường minh `doc_version` đã tồn tại trên `(project_id, source_id, branch, doc_key)` → trả **`409 Conflict`** (không ghi đè lặng lẽ bằng `INSERT OR REPLACE`).
   - Các lệnh mutate hỗ trợ `expected_parent_version` và `expected_state` → trả **`409 Conflict`** nếu phát hiện ghi đè đồng thời.
   - Server **luôn tự tính lại** `unit_sha256` từ `markdown_text` (không tin hash do client gửi lên).
4. **Chính sách Phê duyệt Bắt buộc (Q1 — LOCKED) & Bảo vệ Tương thích ngược**:
   - **Mặc định BẬT (`require_doc_approval=true`)** đối với toàn bộ tài liệu quản trị & dùng chung (`scope="project_shared"` hoặc `doc_role IN ('prd', 'srs', 'brd', 'adr', 'api_contract', 'release_notes', 'test_plan', 'architecture', 'spec')`) trên mọi lượt upload từ Web UI (xác định qua `auth_method == "session"` đã xác thực, **không** dùng header dễ giả mạo), mọi môi trường bật `PB_REQUIRE_REST_AUTH=true` hoặc `PB_REQUIRE_DOC_APPROVAL=true`, và mọi dự án được khởi tạo mới qua `POST /master/projects` / `projectbrain_bootstrap_project_hub` **khi có xác thực hoặc cờ env nêu trên**. Mọi `upload`, `push-processed`, `rollback`, `promote`, và `copilot save_as_doc` thuộc nhóm này bắt buộc đi qua `draft -> in_review -> approved -> active`.
   - **Quản trị chính sách theo dự án**: Cung cấp `GET /dms/governance-policy?project_id=P` & `PUT /dms/governance-policy` (chỉ `admin`/`pm`) để xem và cập nhật `project_governance_policies`.
   - **Backward Compatibility Guard (CRITICAL cho 228+ baseline tests)**: Các bài kiểm thử hiện hữu (`tests/test_project_sources_isolation.py#L343,503,597,602`, `tests/test_cross_source_retrieval_mcp.py#L227,361`, `tests/test_agent_hub_bootstrap.py#L359,389`) gọi bootstrap/upload `scope="project_shared"` không kèm auth và truy vấn ngay tài liệu/memory `active`. Vì vậy: `POST /master/projects` và `projectbrain_bootstrap_project_hub` **chỉ tự động gieo (`auto-seed`)** dòng `project_governance_policies(require_doc_approval=1)` khi `PB_REQUIRE_REST_AUTH=true`, `PB_REQUIRE_DOC_APPROVAL=true`, **HOẶC** request đã xác thực. Khi cả 3 điều kiện đều âm tính và dự án chưa có dòng `project_governance_policies` tường minh, lời gọi API không xác thực cũ giữ mặc định `status='active', approval_status='auto_approved'` (trừ khi truyền `initial_status="draft"`).
   - `PATCH /sources/documents/{doc_key}` nếu thay đổi `scope` hoặc `doc_role` sang nhóm cần duyệt sẽ reset `approval_status='draft'` và ghi nhận vào `governance_audit_logs`.
   - `prevent_self_approval=true` theo mặc định: so sánh `actor.username != doc.created_by_username` (từ auth context đã xác thực, không bao giờ lấy từ field `req.author` client tự khai báo).

---

### 4.2 Kiến trúc Lưu trữ 3 Tầng Multi-DB & Migration `014_doc_versioning_v2_and_stakeholders.sql`

#### A. Đồng bộ Schema Multi-DB (Khắc phục Split-Brain giữa Master DB & Project DBs)
Vì Project-Brain vận hành 3 tầng DB (`master`, `pb_proj_<project_id>` root schema, và branch overlay schema), triển khai Migration `014` **BẮT BUỘC** gồm 3 phần đồng bộ:
1. **File Migration Master**: `src/projectbrain/migrations/014_doc_versioning_v2_and_stakeholders.sql` (chạy tự động qua runner hiện hữu).
2. **Cập nhật Bootstrap Schema trong `core/tenant_manager.py`**:
   - Cập nhật `_TENANT_COMMON_STATEMENTS` ([`tenant_manager.py#L369`](file:///Users/macbbook/SourceCodes/Project-Brain/src/projectbrain/core/tenant_manager.py#L369)): định nghĩa bảng `document_versions` mới với đầy đủ cột v2 và ràng buộc `UNIQUE(project_id, source_id, branch, doc_key, version)`; đồng thời **gỡ bỏ** `v3_rca_incidents` khỏi `_TENANT_COMMON_STATEMENTS` ([`tenant_manager.py#L652`](file:///Users/macbbook/SourceCodes/Project-Brain/src/projectbrain/core/tenant_manager.py#L652)).
   - Cập nhật `_ROOT_ONLY_STATEMENTS` ([`tenant_manager.py#L671`](file:///Users/macbbook/SourceCodes/Project-Brain/src/projectbrain/core/tenant_manager.py#L671)): thêm toàn bộ 15 bảng project-root mới (gồm cả 4 bảng tự học `M8`: `ai_feedback_records`, `learned_knowledge_rules`, `learned_rule_applications`, `learned_rule_votes`) + `v3_rca_incidents` hợp nhất.
   - Bổ sung 2 hàm nâng cấp idempotent cho các DB/schema `pb_proj_*` đã tồn tại từ v3.0: `_ensure_doc_v2_columns_on_conn(conn, is_pg)` và `_ensure_v2_project_root_tables_on_conn(conn, is_pg)` chạy tự động khi mở kết nối tenant/root lần đầu.
3. **Phân luồng bảng trong `core/db.py` (`#L29-L60`)**:
   - `_MASTER_ONLY_TABLES`: thêm **`account_persona_profiles`**, **`document_templates`**, **`project_governance_policies`** (nhờ vậy `project_id='__global__'` không bao giờ tạo nhầm DB `pb_proj___global__` và kiểm tra chính sách phê duyệt không cần mở kết nối project DB).
   - `_PROJECT_ROOT_TABLES` (KHÔNG dùng `_PROJECT_NO_BRANCH_TABLES`, **gỡ bỏ `v3_rca_incidents` khỏi `_PROJECT_NO_BRANCH_TABLES` tại [`db.py#L55`](file:///Users/macbbook/SourceCodes/Project-Brain/src/projectbrain/core/db.py#L55)** và **bỏ qua non-root schemas khi `fanout`**): thêm **`document_reviews`**, **`document_comments`**, **`document_baselines`**, **`document_baseline_items`**, **`governance_audit_logs`**, **`requirements`**, **`requirement_revisions`**, **`requirement_links`**, **`uat_cycles`**, **`uat_executions`**, **`release_waivers`**, **`ai_feedback_records`**, **`learned_knowledge_rules`**, **`learned_rule_applications`**, **`learned_rule_votes`**, và hợp nhất **`v3_rca_incidents`** vào `_PROJECT_ROOT_TABLES` (gắn `brain.rca` dùng `core.db.db` trong chế độ SQLite multi-DB + thêm cột idempotent `severity TEXT DEFAULT 'medium'`, `status TEXT DEFAULT 'open'`, `resolved_at BIGINT`, `uat_execution_id TEXT`).
   - **Cấm Cross-DB SQL JOIN**: **TUYỆT ĐỐI KHÔNG** viết câu lệnh SQL `JOIN` giữa bảng thuộc `_MASTER_ONLY_TABLES` (VD: `mcp_accounts`, `account_persona_profiles`, `project_governance_policies`) với bảng thuộc `_PROJECT_ROOT_TABLES` (VD: `ai_feedback_records`, `document_reviews`) — luôn thực hiện 2 truy vấn riêng biệt và ghép dữ liệu trong Python.
   - **Ràng buộc phạm vi `project_id` bắt buộc**: Mọi route thao tác theo ID (`PATCH/DELETE/POST` trên comments, requirements, cycles, executions, waivers, feedback, learned rules) **bắt buộc** nhận `project_id` (query hoặc body) và thực thi SQL với `WHERE id = ? AND project_id = ?`.
4. **Sửa PostgreSQL Overlay View & `UNIQUE` Constraint Collision**:
   - Trong `_create_pg_views_for_branch()` ([`tenant_manager.py#L1178`](file:///Users/macbbook/SourceCodes/Project-Brain/src/projectbrain/core/tenant_manager.py#L1178)): mọi cột mới của `document_versions` phải được thêm **SAU** cột `resolved_tier` (hoặc `DROP VIEW IF EXISTS` trong hàm nâng cấp schema) để PG `CREATE OR REPLACE VIEW` không bao giờ lỗi lệch thứ tự cột; đồng thời bổ sung điều kiện `AND b.source_id = r.source_id` trong subquery `NOT EXISTS` để `__default__` không bao giờ che khuất `__shared__`.
   - Nâng cấp ràng buộc `document_versions` thành `UNIQUE(project_id, source_id, branch, doc_key, version)` (dùng bảng tạm rebuild trên SQLite, `DROP CONSTRAINT` + `ADD CONSTRAINT` trên PG).
   - Thay thế `INSERT OR REPLACE INTO document_versions(...)` tại [`doc_versioning.py#L1327`](file:///Users/macbbook/SourceCodes/Project-Brain/src/projectbrain/graphify_engine/doc_versioning.py#L1327) bằng ANSI `INSERT INTO ... ON CONFLICT (project_id, source_id, branch, doc_key, version) DO UPDATE SET ...`, và nâng cấp `db.translate_query()` thành quote-aware (`_find_placeholders()`) để dấu `?` nằm trong chuỗi literal không bị dịch nhầm sang `%s`.

#### B. Các cột bổ sung an toàn cho bảng `document_versions` & `master_shared_doc_bindings`
- **`document_versions`** (qua `_ensure_doc_v2_columns_on_conn`, append cuối bảng):
  `title TEXT`, `author TEXT DEFAULT 'system'`, `created_by_username TEXT DEFAULT 'system'`, `change_summary TEXT DEFAULT ''`, `tags_json TEXT DEFAULT '[]'`, `folder_path TEXT DEFAULT '/'`, `owner TEXT`, `approval_status TEXT DEFAULT 'auto_approved'`, `approved_by TEXT`, `approved_at BIGINT`, `rollback_from_version TEXT`, `content_mime TEXT DEFAULT 'text/markdown'`, `raw_blob_path TEXT`, `language TEXT DEFAULT 'en'`, `translation_source_ref TEXT`, `supersedes_doc_keys_json TEXT DEFAULT '[]'`, `archived_at BIGINT`, `updated_at BIGINT DEFAULT 0`.
- **`master_shared_doc_bindings`** (bổ sung cột idempotent): `resolution_mode TEXT DEFAULT 'latest_active'` (`latest_approved | latest_active | pinned_version | baseline`), `baseline_tag TEXT`.

#### C. Toàn văn DDL `src/projectbrain/migrations/014_doc_versioning_v2_and_stakeholders.sql`

```sql
-- 014_doc_versioning_v2_and_stakeholders.sql
-- Cross-dialect SQLite & PostgreSQL ANSI DDL (no $$ blocks, no ALTER IF NOT EXISTS).
-- Master DB tables: account_persona_profiles, document_templates, project_governance_policies.
-- Project Root tables (also mirrored in tenant_manager._ROOT_ONLY_STATEMENTS):
--   document_reviews, document_comments, document_baselines, document_baseline_items,
--   governance_audit_logs, requirements, requirement_revisions, requirement_links,
--   uat_cycles, uat_executions, release_waivers,
--   ai_feedback_records, learned_knowledge_rules, learned_rule_applications, learned_rule_votes.

-- === MASTER-ONLY TABLES ===
CREATE TABLE IF NOT EXISTS project_governance_policies (
    project_id TEXT PRIMARY KEY,
    require_doc_approval INTEGER NOT NULL DEFAULT 1, -- Locked Q1: auto-seeded when auth/env enabled
    governed_roles_json TEXT NOT NULL DEFAULT '["prd","srs","brd","adr","api_contract","release_notes","test_plan","architecture","spec"]',
    prevent_self_approval INTEGER NOT NULL DEFAULT 1,
    require_learning_approval INTEGER NOT NULL DEFAULT 1,
    updated_by TEXT NOT NULL DEFAULT 'system',
    updated_at BIGINT NOT NULL
);

CREATE TABLE IF NOT EXISTS account_persona_profiles (
    username TEXT PRIMARY KEY,
    primary_persona TEXT NOT NULL DEFAULT 'developer', -- developer | pm | ba | qc | tech_lead | client
    allowed_personas_json TEXT NOT NULL DEFAULT '["developer"]',
    capabilities_json TEXT NOT NULL DEFAULT '[]',
    default_route TEXT DEFAULT '/app/overview',
    ui_preferences_json TEXT DEFAULT '{}', -- includes {"locale": "vi"|"en"|"ja"}
    updated_at BIGINT NOT NULL
);

CREATE TABLE IF NOT EXISTS document_templates (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL DEFAULT '__global__',
    template_key TEXT NOT NULL,
    title TEXT NOT NULL,
    target_persona TEXT NOT NULL DEFAULT 'ba',
    doc_role TEXT NOT NULL DEFAULT 'spec',
    description TEXT DEFAULT '',
    markdown_template TEXT NOT NULL,
    variables_json TEXT DEFAULT '[]',
    is_builtin INTEGER NOT NULL DEFAULT 0,
    created_by TEXT NOT NULL DEFAULT 'system',
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL,
    UNIQUE(project_id, template_key)
);

-- === PROJECT-ROOT TABLES (ALSO REGISTERED IN _ROOT_ONLY_STATEMENTS) ===
CREATE TABLE IF NOT EXISTS document_reviews (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    source_id TEXT NOT NULL DEFAULT '__default__',
    branch TEXT NOT NULL DEFAULT 'main',
    doc_key TEXT NOT NULL,
    version TEXT NOT NULL,
    reviewer_username TEXT NOT NULL,
    reviewer_persona TEXT DEFAULT 'tech_lead',
    decision TEXT NOT NULL DEFAULT 'pending', -- pending | approved | changes_requested | rejected
    comment TEXT DEFAULT '',
    created_at BIGINT NOT NULL,
    decided_at BIGINT,
    UNIQUE(project_id, source_id, branch, doc_key, version, reviewer_username)
);
CREATE INDEX IF NOT EXISTS idx_doc_reviews_lookup
    ON document_reviews(project_id, doc_key, version, decision);

CREATE TABLE IF NOT EXISTS document_comments (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    source_id TEXT NOT NULL DEFAULT '__default__',
    branch TEXT NOT NULL DEFAULT 'main',
    doc_key TEXT NOT NULL,
    version TEXT NOT NULL,
    unit_index INTEGER,
    parent_comment_id TEXT,
    author_username TEXT NOT NULL,
    author_persona TEXT DEFAULT 'developer',
    visibility TEXT NOT NULL DEFAULT 'internal', -- internal | client_visible
    body TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open', -- open | resolved
    resolved_by TEXT,
    resolved_at BIGINT,
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_doc_comments_doc_scope
    ON document_comments(project_id, source_id, branch, doc_key, version, visibility, status);

CREATE TABLE IF NOT EXISTS document_baselines (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    release_tag TEXT NOT NULL,
    title TEXT NOT NULL,
    description TEXT DEFAULT '',
    client_summary TEXT DEFAULT '',
    branch TEXT NOT NULL DEFAULT 'main',
    status TEXT NOT NULL DEFAULT 'draft', -- draft | frozen | released | deprecated
    readiness_score DOUBLE PRECISION,
    created_by TEXT NOT NULL DEFAULT 'system',
    frozen_by TEXT,
    frozen_at BIGINT,
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL,
    UNIQUE(project_id, release_tag)
);
CREATE INDEX IF NOT EXISTS idx_doc_baselines_proj
    ON document_baselines(project_id, status);

CREATE TABLE IF NOT EXISTS document_baseline_items (
    id TEXT PRIMARY KEY,
    baseline_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    source_id TEXT NOT NULL DEFAULT '__default__',
    branch TEXT NOT NULL DEFAULT 'main',
    doc_key TEXT NOT NULL,
    version TEXT NOT NULL,
    doc_role TEXT DEFAULT 'general',
    file_sha256 TEXT,
    approval_status TEXT DEFAULT 'approved',
    pinned_at BIGINT NOT NULL,
    UNIQUE(baseline_id, source_id, branch, doc_key)
);
CREATE INDEX IF NOT EXISTS idx_baseline_items_doc_lookup
    ON document_baseline_items(project_id, source_id, branch, doc_key, version);

-- Append-only Hash-Chained Governance Audit Log
CREATE TABLE IF NOT EXISTS governance_audit_logs (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    source_id TEXT NOT NULL DEFAULT '__default__',
    branch TEXT NOT NULL DEFAULT 'main',
    entity_type TEXT NOT NULL DEFAULT 'document', -- document | baseline | requirement | uat_cycle | uat_execution | waiver | persona | tracker | export | authz
    entity_key TEXT NOT NULL, -- doc_key, release_tag, req_code, cycle_code, username
    version TEXT,
    action TEXT NOT NULL,
    actor_username TEXT NOT NULL DEFAULT 'system',
    actor_role TEXT NOT NULL DEFAULT 'system',
    actor_persona TEXT DEFAULT 'developer',
    auth_method TEXT DEFAULT 'internal', -- session | pat | bearer | internal
    credential_id TEXT,
    ip_address TEXT,
    user_agent TEXT,
    status TEXT NOT NULL DEFAULT 'success', -- success | denied | failed
    summary TEXT DEFAULT '',
    before_state_json TEXT DEFAULT '{}',
    after_state_json TEXT DEFAULT '{}',
    prev_hash TEXT NOT NULL DEFAULT '',
    entry_hash TEXT NOT NULL DEFAULT '',
    created_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_gov_audit_doc
    ON governance_audit_logs(project_id, entity_type, entity_key, created_at);

CREATE TABLE IF NOT EXISTS requirements (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    branch TEXT NOT NULL DEFAULT 'main',
    req_code TEXT NOT NULL,
    title TEXT NOT NULL,
    description TEXT DEFAULT '',
    gherkin_ac TEXT DEFAULT '',
    req_type TEXT NOT NULL DEFAULT 'functional',
    priority TEXT NOT NULL DEFAULT 'P1', -- P0 | P1 | P2 | P3
    status TEXT NOT NULL DEFAULT 'draft', -- draft | in_review | approved | implemented | verified | deprecated
    source_id TEXT NOT NULL DEFAULT '__shared__',
    doc_key TEXT,
    doc_version TEXT,
    unit_index INTEGER,
    unit_sha256 TEXT,
    parent_req_id TEXT,
    superseded_by TEXT,
    owner TEXT,
    tags_json TEXT DEFAULT '[]',
    created_by TEXT NOT NULL DEFAULT 'system',
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL,
    UNIQUE(project_id, branch, req_code)
);
CREATE INDEX IF NOT EXISTS idx_requirements_proj_status
    ON requirements(project_id, branch, status, priority);
CREATE INDEX IF NOT EXISTS idx_requirements_doc_anchor
    ON requirements(project_id, doc_key, doc_version, unit_index);

CREATE TABLE IF NOT EXISTS requirement_revisions (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    requirement_id TEXT NOT NULL,
    revision_no INTEGER NOT NULL,
    doc_key TEXT,
    doc_version TEXT,
    unit_index INTEGER,
    unit_sha256 TEXT,
    title TEXT NOT NULL,
    gherkin_ac TEXT DEFAULT '',
    change_reason TEXT DEFAULT '',
    changed_by TEXT NOT NULL DEFAULT 'system',
    created_at BIGINT NOT NULL,
    UNIQUE(project_id, requirement_id, revision_no)
);

CREATE TABLE IF NOT EXISTS requirement_links (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    requirement_id TEXT NOT NULL,
    target_type TEXT NOT NULL, -- code_symbol | api_route | test_intent | uat_execution | cross_source_relation | external_ticket
    target_source_id TEXT NOT NULL DEFAULT '__default__',
    target_branch TEXT NOT NULL DEFAULT 'main',
    target_ref TEXT NOT NULL,
    target_label TEXT DEFAULT '',
    link_origin TEXT NOT NULL DEFAULT 'manual',
    verification_status TEXT NOT NULL DEFAULT 'unverified', -- unverified | passed | failed | drifted | blocked
    confidence DOUBLE PRECISION DEFAULT 1.0,
    metadata_json TEXT DEFAULT '{}',
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL,
    UNIQUE(project_id, requirement_id, target_type, target_source_id, target_branch, target_ref)
);
CREATE INDEX IF NOT EXISTS idx_req_links_req
    ON requirement_links(project_id, requirement_id, target_type);

CREATE TABLE IF NOT EXISTS uat_cycles (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    cycle_code TEXT NOT NULL,
    title TEXT NOT NULL,
    cycle_type TEXT NOT NULL DEFAULT 'uat', -- uat | regression | smoke | release_gate
    parent_cycle_id TEXT,
    release_tag TEXT,
    branch TEXT NOT NULL DEFAULT 'main',
    source_id TEXT NOT NULL DEFAULT '__default__',
    doc_key TEXT,
    doc_version TEXT,
    status TEXT NOT NULL DEFAULT 'planned', -- planned | in_progress | signoff_ready | signed_off | rejected | archived
    owner_username TEXT NOT NULL DEFAULT 'system',
    signoff_by TEXT,
    signoff_notes TEXT DEFAULT '',
    signoff_at BIGINT,
    client_signoff_by TEXT,
    client_signoff_at BIGINT,
    client_signoff_status TEXT, -- NULL | approved | rejected | conditional
    client_signoff_notes TEXT DEFAULT '',
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL,
    UNIQUE(project_id, cycle_code)
);
CREATE INDEX IF NOT EXISTS idx_uat_cycles_proj
    ON uat_cycles(project_id, release_tag, status);

CREATE TABLE IF NOT EXISTS uat_executions (
    id TEXT PRIMARY KEY,
    cycle_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    requirement_id TEXT,
    test_intent_id TEXT,
    title TEXT NOT NULL,
    priority TEXT NOT NULL DEFAULT 'P1', -- P0 | P1 | P2 | P3
    steps_json TEXT DEFAULT '[]',
    expected_result TEXT DEFAULT '',
    actual_result TEXT DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending', -- pending | pass | fail | blocked | skipped | retest_ready
    severity TEXT DEFAULT 'medium', -- critical | high | medium | low
    retest_count INTEGER NOT NULL DEFAULT 0,
    fix_commit_sha TEXT,
    executed_by TEXT,
    executed_at BIGINT,
    evidence_artifact_ids_json TEXT DEFAULT '[]',
    rca_incident_id TEXT,
    external_ticket_ref TEXT,
    notes TEXT DEFAULT '',
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_uat_exec_cycle_rca
    ON uat_executions(project_id, cycle_id, status, rca_incident_id);
CREATE INDEX IF NOT EXISTS idx_uat_exec_req
    ON uat_executions(project_id, requirement_id);

CREATE TABLE IF NOT EXISTS release_waivers (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    release_tag TEXT NOT NULL,
    blocker_type TEXT NOT NULL, -- critical_rca | p0_uat_fail | unapproved_doc | contract_drift | threshold
    blocker_ref TEXT NOT NULL,
    severity TEXT NOT NULL DEFAULT 'high', -- critical | high | medium
    reason TEXT NOT NULL,
    mitigation_plan TEXT DEFAULT '',
    approved_by TEXT NOT NULL,
    co_approved_by TEXT, -- required for severity='critical' (dual sign-off)
    expires_at BIGINT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active', -- active | expired | revoked
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_release_waivers_tag
    ON release_waivers(project_id, release_tag, status);

-- === M8: AI SELF-LEARNING FEEDBACK & ACCOUNTABILITY TABLES (_PROJECT_ROOT_TABLES) ===
CREATE TABLE IF NOT EXISTS ai_feedback_records (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    source_id TEXT NOT NULL DEFAULT '__default__',
    branch TEXT NOT NULL DEFAULT 'main',
    source_surface TEXT NOT NULL, -- pm_search | copilot | spec_studio | doc_semantic_diff | ai_oracle | diff_to_tests | doc_comment | rtm | portal | mcp_tool
    feedback_type TEXT NOT NULL, -- wrong_fact | outdated_doc | missing_context | domain_rule | hallucination | tone_format | stakeholder_decision
    severity TEXT NOT NULL DEFAULT 'medium', -- critical | high | medium | low
    doc_key TEXT,
    doc_version TEXT,
    unit_index INTEGER,
    requirement_id TEXT,
    comment_id TEXT,
    query_text TEXT DEFAULT '',
    ai_original_answer TEXT DEFAULT '',
    ai_provider_used TEXT DEFAULT '',
    ai_model_used TEXT DEFAULT '',
    source_memory_ids_json TEXT DEFAULT '[]',
    user_correction_text TEXT NOT NULL,
    rationale TEXT DEFAULT '',
    submitted_by_username TEXT NOT NULL,
    submitted_by_persona TEXT NOT NULL DEFAULT 'developer',
    submitted_by_role TEXT NOT NULL DEFAULT 'collaborator',
    responsible_owner TEXT,
    visibility TEXT NOT NULL DEFAULT 'internal', -- internal | client_visible
    status TEXT NOT NULL DEFAULT 'pending_review', -- pending_review | approved_learned | rejected | needs_info | superseded
    reviewed_by_username TEXT,
    reviewed_at BIGINT,
    review_notes TEXT DEFAULT '',
    learned_rule_id TEXT,
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_feedback_proj_status
    ON ai_feedback_records(project_id, status, created_at);
CREATE INDEX IF NOT EXISTS idx_feedback_submitter
    ON ai_feedback_records(project_id, submitted_by_username);
CREATE INDEX IF NOT EXISTS idx_feedback_doc_anchor
    ON ai_feedback_records(project_id, doc_key, doc_version);

CREATE TABLE IF NOT EXISTS learned_knowledge_rules (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    source_id TEXT NOT NULL DEFAULT '__shared__',
    branch TEXT NOT NULL DEFAULT 'main',
    feedback_id TEXT NOT NULL,
    rule_code TEXT NOT NULL, -- e.g. LR-042
    scope_type TEXT NOT NULL DEFAULT 'project', -- project | source | doc_key | persona
    target_doc_key TEXT,
    target_doc_version TEXT, -- anchored doc version for auto-staleness on vN+1 / rollback / archive
    target_unit_sha256 TEXT, -- anchored unit hash for auto-staleness detection
    target_persona TEXT,
    trigger_pattern TEXT NOT NULL,
    wrong_pattern_summary TEXT DEFAULT '',
    verified_correction TEXT NOT NULL,
    visibility TEXT NOT NULL DEFAULT 'internal', -- internal | client_visible
    contributed_by_username TEXT NOT NULL,
    contributed_by_persona TEXT NOT NULL DEFAULT 'developer',
    responsible_owner TEXT,
    approved_by_username TEXT NOT NULL,
    approved_at BIGINT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active', -- active | needs_revalidation | superseded | revoked
    superseded_by_rule_id TEXT,
    hsg_memory_id TEXT,
    times_applied INTEGER NOT NULL DEFAULT 0,
    positive_confirmations INTEGER NOT NULL DEFAULT 0,
    re_reported_errors INTEGER NOT NULL DEFAULT 0,
    last_applied_at BIGINT,
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL,
    UNIQUE(project_id, rule_code)
);
CREATE INDEX IF NOT EXISTS idx_learned_rules_active
    ON learned_knowledge_rules(project_id, status, source_id, visibility);
CREATE INDEX IF NOT EXISTS idx_learned_rules_doc
    ON learned_knowledge_rules(project_id, target_doc_key);
CREATE INDEX IF NOT EXISTS idx_learned_rules_contributor
    ON learned_knowledge_rules(project_id, contributed_by_username);

CREATE TABLE IF NOT EXISTS learned_rule_applications (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    rule_id TEXT NOT NULL,
    source_surface TEXT NOT NULL,
    query_hash TEXT NOT NULL,
    actor_username TEXT,
    outcome TEXT NOT NULL DEFAULT 'applied', -- applied | helpful | flagged_wrong
    created_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_rule_apps_rule
    ON learned_rule_applications(project_id, rule_id, created_at);

-- Deduplicated Per-User Effectiveness Votes (prevents single-user Denial-of-Learning spam)
CREATE TABLE IF NOT EXISTS learned_rule_votes (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    rule_id TEXT NOT NULL,
    actor_username TEXT NOT NULL,
    outcome TEXT NOT NULL, -- helpful | flagged_wrong
    notes TEXT DEFAULT '',
    updated_at BIGINT NOT NULL,
    UNIQUE(project_id, rule_id, actor_username)
);
CREATE INDEX IF NOT EXISTS idx_rule_votes_rule
    ON learned_rule_votes(project_id, rule_id, outcome);

-- Additional Performance Indexes on Tenant Tables (also added in _TENANT_COMMON_STATEMENTS)
CREATE INDEX IF NOT EXISTS idx_doc_units_version
    ON document_units(project_id, source_id, branch, doc_key, version, unit_index);
CREATE INDEX IF NOT EXISTS idx_doc_versions_scope_status
    ON document_versions(project_id, source_id, branch, status, approval_status, doc_key);
```

---

### 4.3 Hợp đồng REST API, MCP Tools & CLI (DMS v2)

> **Lưu ý Bảo mật Định tuyến**: Toàn bộ endpoint DMS mới sử dụng prefix **`/dms/*`** và **`/sources/documents/*`** (tuyệt đối KHÔNG dùng `/docs/*` vì xung đột Swagger UI). Xem chi tiết kiểm soát tại Mục 4.5.

#### A. REST API Contracts (`routes/sources.py` & `routes/docs_governance.py`)

| Method & Path | Parameters / Body | Response Schema (Tóm tắt) | Quyền tối thiểu |
| :--- | :--- | :--- | :--- |
| `GET /sources/documents` *(Nâng cấp)* | `project_id`, `branch?`, `status=active\|all\|draft\|approved\|deprecated\|archived`, `approval_status?`, `source_id?`, `include_shared=true`, `doc_role?`, `tag?`, `folder_path?`, `language?`, `q?` | `{project_id, total, documents: [{id, doc_key, title, version, status, approval_status, created_by_username, owner, folder_path, tags, doc_role, scope, source_id, language, translation_source_ref, is_translation_stale, total_units, created_at, updated_at}]}` | `reader` *(client bị lọc cứng `status='active' AND approval_status IN ('approved','auto_approved')`)* |
| `POST /sources/upload-batch` *(Mới)* | Multipart: `files[]` hoặc 1 `.zip` + `project_id`, `branch`, `source_id?`, `scope`, `folder_path?`, `initial_status?` | `{status, uploaded: [...], skipped_unchanged: [...], errors: [...]}` *(áp dụng giới hạn ZIP bomb)* | `collaborator` (`doc:write`) |
| `GET /sources/documents/search-history` *(Mới)* | `project_id`, `q`, `branch?`, `source_id?`, `include_superseded=true`, `limit=30` | `{query, hits: [{doc_key, version, status, unit_index, unit_title, snippet}]}` | `reader` *(chặn `portal:only`)* |
| `GET /sources/documents/{doc_key}/versions` *(Fix GAP-03)* | `project_id`, `branch?`, **`source_id?`**, `include_archived=false` | `{project_id, doc_key, source_id, versions: [...]}` | `reader` *(lọc approved cho `portal:only`)* |
| `GET /sources/documents/{doc_key}/versions/{version}/content` *(Mới - GAP-02)* | `project_id`, `branch=main`, `source_id?`, `format=markdown\|units\|both`, **`unit_offset=0`**, **`unit_limit=100`** | `{doc_key, version, title, status, approval_status, total_units, unit_offset, unit_limit, markdown_content, units: [...]}` | `reader` |
| `GET /sources/documents/{doc_key}/versions/{version}/download` *(Mới - GAP-02)* | `project_id`, `branch=main`, `source_id?`, `format=original\|md\|docx\|pdf`, `include_cover=true` | `FileResponse`/`StreamingResponse` có header `Content-Disposition: attachment`, `X-Content-Type-Options: nosniff`, `Content-Security-Policy: sandbox` (DOCX kèm trang bìa & bảng lịch sử sửa đổi; offload `python-docx` sang `asyncio.to_thread()`) | `reader` (`export:download`) |
| `GET /sources/documents/{doc_key}/diff` *(Nâng cấp - GAP-03)* | `from_version`, `to_version`, `project_id`, `branch=main`, `from_branch?`, `to_branch?`, **`source_id?`**, `from_source_id?`, `to_source_id?`, `include_content=false`, `include_line_diff=false`, `ai_summary=false`, `unit_offset=0`, `unit_limit=100` | Chỉ select metadata khi `include_content=false`; offload `difflib.unified_diff` sang `asyncio.to_thread()`; giữ nguyên khóa cũ + tùy chọn `from_markdown`, `to_markdown`, `unified_diff`, `ai_semantic_summary`, `provider_used`, `fallback_reason` | `reader` *(chặn `portal:only` đối với draft)* |
| `POST /sources/documents/{doc_key}/rollback` *(Mới - GAP-04)* | `{project_id, branch="main", source_id?, target_version, new_version?, expected_parent_version?, reason, activate=true}` | `{status, doc_key, new_version, rollback_from_version, total_units, ocr_calls: 0, reused_vectors, reembedded_units, audit_id}` | `collaborator` (`doc:write`) |
| `PATCH /sources/documents/{doc_key}` *(Mới - GAP-04)* | `{project_id, branch="main", source_id?, version?, expected_state?, title?, owner?, folder_path?, doc_role?, scope?, tags?, language?, translation_source_ref?, supersedes_doc_keys?, change_summary?}` | `{status, doc_key, updated_fields, approval_reset: bool, document}` | `collaborator` (`doc:write`) |
| `DELETE /sources/documents/{doc_key}` & `POST /sources/documents/{doc_key}/restore` | `project_id`, `branch="main"`, `source_id?`, `version?`, `mode=archive\|deprecate`, `reason?` | `409 Conflict` nếu bị ghim trong `frozen`/`released` baseline; `archive` xóa active vectors+graph; `restore` đưa về `status='draft'` | `collaborator` (draft) / `pm` hoặc `admin` (active) |
| `POST /sources/documents/{doc_key}/versions/{version}/transition` | `{project_id, branch="main", source_id?, expected_state?, action: "submit_review"\|"approve"\|"request_changes"\|"reject"\|"publish"\|"deprecate"\|"restore", comment?, reviewers?: string[]}` | `{status, doc_key, version, old_state, new_state, approval_status, review_id?, audit_id}` *(chặn self-approval & default seed token)* | Theo Transition Guard (4.1 & 4.5) |
| `GET / POST /sources/documents/{doc_key}/versions/{version}/comments` & `PATCH .../comments/{comment_id}` | Yêu cầu `project_id`; hỗ trợ `unit_index?`, `parent_comment_id?`, `visibility=internal\|client_visible`, `body`, `status=open\|resolved` | `client` chỉ nhận `visibility='client_visible'` và chỉ tạo được `visibility='client_visible'` | `reader` (GET) / `collaborator` hoặc `client` có `doc:comment` (POST) |
| `GET /sources/documents/{doc_key}/audit` | `project_id`, `source_id?`, `branch?`, `limit=50` | `{doc_key, chain_valid: bool, logs: [...]}` | `reader` *(chặn `portal:only`)* |
| `GET /sources/documents/{doc_key}/impact` *(Thuộc `ba-requirements-rtm`)* | `project_id`, `from_version`, `to_version`, `branch="main"`, `source_id?`, `relation_depth=2` | `{doc_key, changed_units, openapi_breaking_changes, impacted_requirements, impacted_code_symbols, impacted_cross_source_contracts, impacted_test_intents, suggested_test_dag, risk_level}` | `reader` *(chặn `portal:only`)* |
| `GET / POST /dms/baselines`, `POST /dms/baselines/{release_tag}/freeze`, `GET /dms/baselines/compare` | `project_id`, `base_tag`, `target_tag` (compare CR Delta Report) | `{baseline, items}` / `{added_docs, removed_docs, changed_docs: [{doc_key, from_ver, to_ver, diff_summary, impacted_reqs}]}` | `collaborator` (`doc:baseline`) |
| `GET / POST / PUT /dms/templates` | `{project_id, template_key, title, target_persona, doc_role, markdown_template, variables}` | `{templates: [...]}` *(lưu tại Master DB)* | `reader` (GET) / `collaborator` (POST/PUT) |
| `GET / PUT /dms/governance-policy` *(Mới)* | `project_id`, `{require_doc_approval?, governed_roles?, prevent_self_approval?, require_learning_approval?}` | `{policy: {...}}` *(lưu tại Master DB `project_governance_policies`)* | `reader` (GET) / `pm` hoặc `admin` (PUT) |
| `GET /notifications/feed` *(Mới)* | `project_id`, `unread_only=false`, `limit=30` | Feed sự kiện nhẹ tổng hợp từ `document_reviews` pending, `document_comments` mới, `uat_executions` `retest_ready`, `release_waivers` sắp hết hạn | `reader` |

#### B. FastMCP Tools (`src/projectbrain/ai/mcp.py`) & CLI Commands (`src/projectbrain/main.py`)
1. **Nâng cấp MCP Tools hiện hữu** (gắn `ToolAnnotations(readOnlyHint=True)` + fix `parse_tenant_spec()` + hỗ trợ `source_id`):
   - `projectbrain_list_document_versions(..., source_id: Optional[str] = None)`
   - `projectbrain_diff_document_versions(..., source_id: Optional[str] = None, include_content: bool = False, include_line_diff: bool = False)`
2. **9 MCP Tools mới** (bắt buộc khai báo `ToolAnnotations(readOnlyHint=...)` và kiểm tra `ContextVar` persona/project):
   - `projectbrain_get_document_content` (`readOnlyHint=True`)
   - `projectbrain_rollback_document_version` (`readOnlyHint=False`)
   - `projectbrain_analyze_document_impact` (`readOnlyHint=True`)
   - `projectbrain_query_rtm` (`readOnlyHint=True`)
   - `projectbrain_get_release_readiness` (`readOnlyHint=True`)
   - `projectbrain_get_uat_status` (`readOnlyHint=True`)
   - `projectbrain_submit_feedback` (`readOnlyHint=False` — gửi góp ý/sửa lỗi AI từ IDE)
   - `projectbrain_query_learned_rules` (`readOnlyHint=True` — tra cứu các quy tắc đã học đang hiệu lực)
   - `projectbrain_trace_feedback_attribution` (`readOnlyHint=True` — truy vết ai góp ý, ai duyệt, ai chịu trách nhiệm)
3. **10 CLI Commands mới** (`src/projectbrain/main.py`):
   `list-docs`, `doc-versions`, `doc-diff`, `doc-rollback`, `doc-export`, `sync-docs <project_id> <dir_path>`, `release-readiness`, `feedback-list`, `learning-rules`, `learning-attribution`.

---

### 4.4 Thuật toán Cốt lõi (Core Algorithms)

#### 4.4.1 Non-Destructive Rollback (`vK -> vN+1` với Zero-ReOCR & Smart Vector Reuse)
1. Trong khóa `(project_id, source_id, branch, doc_key)`, tìm `target_version=vK` trên `branch` hiện tại hoặc dọc theo **branch lineage** (`_get_doc_branch_lineage`), nạp `document_units` theo `unit_index ASC`.
2. Tính `new_version = next_doc_version(...)` (hoặc kiểm tra `new_version` tường minh chưa tồn tại → `409 Conflict`).
3. Xác định trạng thái đích: nếu `activate=False` hoặc dự án có `require_doc_approval=true` → tạo bản `status='draft', approval_status='draft'` (tuyệt đối **không** supersede `active` hiện hành và **không** tạo vectors sống).
4. **Zero-ReOCR & Smart Vector Reuse** (khi `activate=True` và không bị chặn bởi `require_doc_approval`):
   - **0 lần gọi OCR**: Tái sử dụng hoàn toàn `document_units.markdown_text` đã lưu.
   - **0 lần gọi embedding** cho mọi unit mà `memory_ids_json` hoặc một bản khác cùng `unit_sha256` vẫn còn vector trong `vector_store` (nhân bản qua `clone_memory_with_vectors()`). Chỉ re-embed cục bộ cho các unit có vector đã bị dọn vật lý trong đợt supersede trước đó, và báo cáo minh bạch `ocr_calls: 0`, `reused_vectors`, `reembedded_units`.
5. Supersede bản `active` cũ, đồng bộ GraphStore delta, và ghi `governance_audit_logs(action='rollback')`.

#### 4.4.2 Branch-to-Root Document Promotion (`promote_branch_documents` — Ordered & Reversible)
Khắc phục triệt để `GAP-06` trong `POST /graphify/promote` (mở rộng `PromoteRequest` với `source_id: Optional[str] = None`, `include_documents: bool = True`, `dry_run: bool = False`):
1. **Chế độ `dry_run=true`**: Trả về danh sách tài liệu, xung đột phiên bản và requirements dự kiến sẽ promote mà không ghi DB.
2. **Thứ tự nguyên tử bắt buộc**: Chạy **`promote_branch_documents(...)` TRƯỚC** khi gọi `GraphStore.promote_branch_to_root()` (tránh việc `DROP SCHEMA CASCADE` / unlink `.sqlite` xóa mất dữ liệu nhánh con trước khi đọc).
3. Trong `promote_branch_documents(...)`:
   - Đọc tất cả `document_versions` (`status IN ('active', 'approved')`) và các bản ghi xóa có chủ đích (`delete_tombstone` / `status='archived'` — **không** dùng chung shadow `memory_overlay_tombstones` vốn chỉ phục vụ che khuất cục bộ).
   - Với mỗi `doc_key` thay đổi `file_sha256`: nhân bản sang `target_branch` (nếu dự án bật `require_doc_approval=true`, đưa vào `draft` trên nhánh đích; ngược lại activate và dọn sạch `memories`/`vectors` của phiên bản `active` cũ bị supersede trên `target_branch`).
   - Đồng thời sao chép/re-anchor các `requirements` đã `approved`/`verified` của nhánh nguồn sang `target_branch`.
4. Chạy `GraphStore.promote_branch_to_root(...)`. **Compensating Rollback**: nếu bước promote graph ném ngoại lệ, tự động hoàn tác các `document_versions`/`requirements` vừa tạo trên `target_branch` (lưu `promoted_doc_ids` snapshot) và trả HTTP 500 kèm mã tương quan (`correlation_id`).

#### 4.4.3 Document Version Impact Analysis (`analyze_document_version_impact` — Thuộc `ba-requirements-rtm`)
1. Tính `diff_document_versions(..., include_content=True)` → `changed_units`.
2. **Structural OpenAPI Breaking-Change Detection**: Nếu `doc_role == 'api_contract'` hoặc file `.yaml`/`.json` OpenAPI, so sánh AST endpoint/method/required-params/response-schema giữa `from_version` và `to_version` để chỉ rõ các breaking changes (xóa endpoint, thêm required field, đổi kiểu trả về).
3. **Tầng BA Requirements**: Truy vấn `requirements` neo vào `(doc_key, unit_index)` hoặc trùng `unit_sha256` cũ → gắn cảnh báo `drifted` và gợi ý **Re-anchor**.
4. **Tầng Code & Cross-Source** (tối ưu hiệu năng: nạp `store.get_resolved_subgraph()` **đúng 1 lần** cho cả request): gọi `UnifiedKBBuilder.trace_code_and_docs()` (đã tiêm `store` & thêm `source_id`) và hàm tách riêng **`tenant_manager.analyze_cross_source_impact()`** (trích xuất từ logic inline hiện tại trong `ai/mcp.py`).
5. **Tầng QC Test DAG**: Chuyển `changed_units` + `impacted_files` qua `brain.planner` để trả `impacted_test_intents` & `suggested_test_dag`.

---

### 4.5 Security, RBAC & Compliance Controls (Hardened Baseline)

1. **Loại bỏ Lỗ hổng Swagger Auth Bypass (`server/api.py#L832`)**:
   - Đổi toàn bộ route `/docs/baselines` & `/docs/templates` sang **`/dms/baselines`** và **`/dms/templates`**.
   - Thu hẹp miễn trừ auth tại [`server/api.py#L832`](file:///Users/macbbook/SourceCodes/Project-Brain/src/projectbrain/server/api.py#L832) từ `path.startswith("/docs/")` thành danh sách chính xác `{"/docs", "/docs/oauth2-redirect", "/openapi.json", "/redoc"}`.
   - Thêm `/dms`, `/ba`, `/qa`, `/portal`, `/learning`, `/notifications` vào `_PROTECTED_REST_PREFIXES` (`api.py#L92`).
2. **Default-Deny `portal:only` (`client`) & `_CLIENT_ALLOWED_WRITE_PATTERNS` (Q3 — LOCKED) trên cả REST lẫn MCP**:
   - Trong cả `rest_auth_middleware` và `_McpAsgiMiddleware`, tài khoản có capability `portal:only` bị áp dụng **default-deny allowlist**:
     - **GET được phép**: `GET /auth/me`, `GET /portal/*`, `GET /sources/documents`, `GET /sources/documents/{doc_key}/versions`, `GET /sources/documents/{doc_key}/diff`, `GET .../content`, `GET .../download` (tất cả đều cưỡng chế `status='active' AND approval_status IN ('approved','auto_approved')`), `GET .../comments` (`visibility='client_visible'`), `GET /learning/feedback` (`visibility='client_visible'`), `GET /learning/rules` (`status='active' AND visibility='client_visible'`), `GET /notifications/feed`. (**ĐÃ GỠ BỎ** `GET /kb/exports/list` và `GET /kb/exports/download` khỏi `portal:only` — khách hàng chỉ tải gói tài liệu qua `/portal/release-pack.zip` và `/sources/documents/.../download` để không bao giờ lộ codebase/graph export chưa lọc).
     - **POST được phép duy nhất qua `_CLIENT_ALLOWED_WRITE_PATTERNS` trong `server/api.py`** (áp dụng rate limit theo từng user + giới hạn độ dài ký tự + kiểm tra `project_id` & `allowed_projects`):
       1. `POST /sources/documents/{doc_key}/versions/{version}/comments`: cưỡng chế `visibility='client_visible'`, `len(body) <= 4000`, tài liệu phải `active`+`approved`, và nếu có `parent_comment_id` phải xác thực comment cha thuộc đúng `(project_id, doc_key, version)` và có `visibility='client_visible'`.
       2. `POST /learning/feedback`: cưỡng chế `visibility='client_visible'`, `len(user_correction_text) <= 4000`, tự động **gỡ bỏ (`strip`)** `requirement_id` & `source_memory_ids` khỏi payload, luôn vào `pending_review`.
       3. `POST /portal/uat/cycles/{cycle_id}/client-signoff`: bắt buộc `project_id` trong body + `WHERE id = ? AND project_id = ?`, điều kiện tiên quyết `cycle_type IN ('uat','release_gate') AND status IN ('signoff_ready','signed_off')`, `len(client_signoff_notes) <= 2000`, trả **`409 Conflict`** nếu `client_signoff_status` đã được ký trước đó (bất biến sau khi ký; muốn ký lại phải clone chu kỳ mới), chỉ ghi 4 cột `client_signoff_*`.
     - **Chặn cứng `403 Forbidden`**: Mọi route ghi khác, `/kb/exports/*`, `/mcp` (trừ khi bật cờ riêng cho phép tool đọc approved-only), `/plugins/*`, `/pm/ai-settings`, `/master/topology`, `/audit`, `/impact`, `/search-history`, `/memory/search`, `/learning/feedback/*/review`, `/learning/rules/*/rate`, `/learning/rules/*/revoke`, và mọi tài liệu `draft`/`archived`.
   - **MCP Context & Write-Tool Guard**: Truyền đầy đủ `(username, role, persona, capabilities, allowed_projects)` qua `ContextVar` vào FastMCP; bắt buộc gắn `ToolAnnotations(readOnlyHint=...)`; thêm `"rollback"`, `"approve"`, `"publish"`, `"transition"`, `"archive"`, `"deprecate"`, `"restore"`, `"signoff"`, `"baseline"`, `"freeze"`, `"comment"`, `"patch"`, `"waive"`, `"feedback"`, `"learn"`, `"revoke"` vào `_WRITE_TOOL_KEYWORDS` (`api.py#L22`).
3. **Cross-Tenant Authorization & Persona Hardening**:
   - Kiểm tra `auth.is_project_allowed(resolved_project_id)` trên cả JSON body, multipart form, query params, và bản ghi đọc từ DB theo ID; **từ chối `403`** nếu bỏ trống `project_id` khi `allowed_projects != "*"`.
   - Tách riêng: `PUT /auth/personas/{username}` (chỉ `admin` mới gán `allowed_personas_json`/`capabilities_json`) và `POST /auth/me/active-persona` (bổ sung vào `is_self_service_auth_route` tại [`server/api.py#L843`](file:///Users/macbbook/SourceCodes/Project-Brain/src/projectbrain/server/api.py#L843), tự chuyển đổi **chỉ trong tập `allowed_personas_json`**, không bao giờ mở rộng role/capability).
   - Mọi kiểm tra quyền luôn áp dụng: `effective_role >= min_role AND capability in effective_capabilities` (tôn trọng `role_scope` thu hẹp của `pb_pat_*` API keys).
   - **Seed Token Guard**: Chặn mọi thao tác phê duyệt/ký xác nhận (`approve`, `publish`, `freeze`, `signoff`, `waive`) với HTTP `403` nếu tài khoản đang dùng token hạt giống mặc định (`has_default_token == True`). Khi xóa tài khoản (`DELETE /auth/accounts/{username}`), cascade-delete dòng tương ứng trong `account_persona_profiles`.
4. **Input, Upload, Path Jail, XSS, Session, SSRF, Webhooks & Prompt Injection**:
   - **Regex & Upload Hygiene**: `doc_key` khớp `^[a-z0-9][a-z0-9_-]{0,127}$`; `version` khớp `^v[0-9]+(?:\.[0-9]+)*$`; kiểm tra extension allowlist + magic bytes; giới hạn ZIP bomb (tối đa **100 MB** sau giải nén, tỷ lệ nén tối đa **20:1**) + `PB_MAX_PDF_PAGES` (mặc định `500`); dùng `defusedxml` cho toàn bộ XML ETL.
   - **Per-Project Path Jail**: `raw_blob_path` nằm trong `.projectbrain/doc_blobs/<sanitized_project_id>/` và KB export nằm trong `docs/kb/<sanitized_project_id>/exports/`; xác thực bắt buộc `resolved.is_relative_to(root)` và `not resolved.is_symlink()`.
   - **Frontend XSS & Session**: Kết xuất Markdown bằng thư viện `DOMPurify` được vendor nội bộ (`static/vendor/dompurify.min.js`) hoặc AST allowlist renderer chặn `javascript:`/`data:` URLs; tooltip Vis.js dùng DOM node `document.createElement` (tuyệt đối không nối chuỗi HTML); chuyển phiên Web UI sang cookie `HttpOnly; SameSite=Lax` (loại bỏ `?token=` trên URL và bỏ lưu token dài hạn trong `localStorage`); bật `Content-Security-Policy`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY` và cấu hình `PB_CORS_ORIGINS` tường minh.
   - **Spreadsheet Formula Injection**: Khi xuất `.xlsx` (RTM & KB), mọi ô chuỗi bắt đầu bằng `=`, `+`, `-`, `@`, `\t`, `\r` được chèn tiền tố `'` để vô hiệu hóa DDE/formula execution.
   - **Outbound SSRF & Webhook Security**: `TrackerBridgePlugin` gọi qua `_validate_outbound_url()` — bắt buộc `https://`, phân giải DNS và chặn Private IP/Loopback/Link-Local/Cloud IMDS (`169.254.169.254`), tắt `follow_redirects=False`, chỉ cho phép nội bộ khi admin đặt tường minh `PB_ALLOW_PRIVATE_TRACKER_URLS=<allowlist>`. Mọi webhook đầu vào (OpenProject/Jira/Linear/GitHub/GitLab) bắt buộc xác thực **HMAC-SHA256** + cửa sổ chống phát lại **300 giây** + cache `nonce`. Mã hóa secret của tracker bằng `PB_SECRET_KEY` (Fernet/AES-GCM) và che dấu trong `_redact_plugin_config()` / `sanitize_secret()`.
   - **Indirect Prompt Injection**: Bọc nội dung tài liệu bằng thẻ biên ngẫu nhiên (`<pb_doc_nonce_...>`) khi gửi LLM; ép đầu ra JSON Schema chặt cho AI Oracle và Diff-to-Testcase; các luật kiểm tra tất định (error codes, regex, threshold) **không bao giờ bị LLM Oracle ghi đè**; gỡ bỏ ảnh gắn URL ngoài (`![](http...)`) khỏi Markdown do Copilot sinh ra.
5. **Hash-Chained Audit, Rate Limiting & Error Hygiene**:
   - Bảng `governance_audit_logs` chỉ cho phép chèn (`append-only`), tính `entry_hash = SHA256(prev_hash || canonical_fields)` theo từng `project_id`, ghi nhận đầy đủ: uploads, approvals, rollbacks, deletes/archives, downloads/exports, UAT sign-offs/overrides, waivers, persona changes, tracker pushes, và các lần từ chối `403`. Xác định `ip_address` chỉ tin `X-Forwarded-For` khi nguồn nằm trong `PB_TRUSTED_PROXIES`.
   - Áp dụng rate limit cho endpoint AI/upload/export và hạn mức dung lượng blob theo dự án (`PB_MAX_PROJECT_BLOB_MB`); mọi lỗi HTTP 500 trả thông báo đã làm sạch kèm `correlation_id` (không rò rỉ stacktrace/SQL).

---

## 5. Deep-Dive Part B: Content & Feature Upgrades for PM, BA, QC & Stakeholders

### 5.1 Ma trận Vai trò, Persona & Phân quyền (Role & Persona Matrix)

| Persona | Base Role khuyến nghị | Capabilities mặc định (`capabilities_json`) | Trang mặc định | Phạm vi truy cập |
| :--- | :--- | :--- | :--- | :--- |
| **`developer`** | `collaborator` / `admin` | `doc:write`, `code:sync`, `kb:build`, `qa:run`, `export:download`, `doc:comment` | `/app/overview` | Đầy đủ Workbench kỹ thuật & Document Hub |
| **`pm`** | `collaborator` / `admin` | `doc:write`, `doc:approve`, `doc:baseline`, `release:gate`, `release:waive`, `learning:approve`, `tracker:sync`, `export:download`, `doc:comment` | `/app/pm/release-gate` | PM Hub, Document Hub, Feedback & Learning Hub, BA RTM (xem), QC UAT (xem) |
| **`ba`** | `collaborator` | `doc:write`, `req:write`, `rtm:export`, `copilot:publish`, `learning:approve`, `export:download`, `doc:comment` | `/app/ba/requirements` | BA Workspace (Requirements, RTM, Spec Studio), Document Hub, Feedback & Learning Hub, Impact Preview |
| **`qc`** | `collaborator` | `qa:etl`, `qa:oracle`, `qa:rca`, `uat:write`, `uat:signoff`, `tracker:push`, `export:download`, `doc:comment` | `/app/qa/workbench` | QC Workbench (ETL, Flow Graph, Oracle, Diff-to-Test), UAT Cycles, RCA Board, Feedback & Learning, RTM |
| **`tech_lead`** | `collaborator` / `admin` | `doc:write`, `doc:approve`, `adr:approve`, `contract:approve`, `release:waive`, `learning:approve`, `code:sync`, `export:download`, `doc:comment` | `/app/docs?view=approvals` | Tech Lead Approval Queue, Document Hub, Feedback & Learning Hub, Cross-Source Hub, Graph/Branch Diff, Release Gate |
| **`client`** *(Q3 — LOCKED)* | `reader` | `portal:only`, `doc:read_approved`, `doc:comment` (`client_visible`), `learning:submit_feedback` (`client_visible`), `uat:client_signoff`, `export:download` | `/app/portal` | **Client/Executive Portal** (default-deny mọi route nội bộ; chỉ mở 3 POST trong `_CLIENT_ALLOWED_WRITE_PATTERNS`) |

---

### 5.2 PM Hub (`pm-release-intelligence`)

1. **Release Readiness Gate Dashboard (`/app/pm/release-gate`)**:
   - Endpoint: `GET /pm/release-readiness?project_id=P&branch=main&release_tag=T&previous_release_tag=T0`.
   - Trọng số mặc định (cấu hình theo dự án): **UAT & Regression Pass Rate (25%)**, **Document Approval Rate (20%)**, **RTM Requirement Coverage (20%)**, **KB Code-Doc Coverage & Freshness (15%)**, **Cross-Source Contract Health (10%)**, **Open Critical/High RCA Incidents (10%)**.
   - **Phân tầng chất lượng, Dual Sign-Off & Xu hướng**: Bắt buộc tách chỉ số theo **`P0 / P1 / P2 / P3`**, hiển thị **`blocked_pct`**, và hiển thị song song cả **Internal QC Sign-off (`signoff_by`)** lẫn **Client UAT Sign-off (`client_signoff_by`, `client_signoff_status`)**; khi có `previous_release_tag`, trả kèm `trend_delta` (+/- so với bản phát hành trước) và `risk_owner` cho từng hạng mục rủi ro.
   - **Governed Release Waivers (`release_waivers`)**:
     - Endpoint `POST /pm/release-readiness/waive` (yêu cầu `release:waive`): cho phép PM/Admin cấp miễn trừ có lý do, kế hoạch giảm thiểu và ngày hết hạn (`expires_at`) cho từng blocker. Đối với blocker mức `critical` (`open_critical_rca` hoặc `p0_uat_fail`), **bắt buộc ký kép (`co_approved_by`)** bởi `tech_lead` hoặc `admin` khác tài khoản.
     - Kết quả quyết định: `GO` (`score >= 85`, 0 blocker), **`GO (With N Waivers)`** (mọi blocker cứng đều có waiver còn hiệu lực), `CONDITIONAL_GO` (`70 <= score < 85`, 0 hard blocker), `NO_GO` (`score < 70` hoặc còn hard blocker chưa có waiver).
2. **Automated Release Notes & Changelog Generator (`/app/pm/release-notes`)**:
   - `POST /pm/release-notes/generate`: tổng hợp từ diff tài liệu giữa 2 baseline/nhánh, requirements đạt `verified`, thay đổi Cross-Source API, và RCA đã đóng; hỗ trợ xuất đồng thời bản kỹ thuật và **`client_summary`** gọn gàng hiển thị trên Client Portal; lưu trực tiếp thành phiên bản `doc_role='release_notes'`.
3. **Risk & Drift Radar + Office Export Center**:
   - Risk Radar gán rõ `owner` và liên kết hành động trực tiếp cho `stale_docs`, `drifted_relations`, `untested_p0_reqs`, `stale_translations`, và cảnh báo từ `M8` (`outdated_doc` feedback chờ xử lý & quy tắc tự học `needs_revalidation`).
   - Office Export Center: gắn nút trực tiếp gọi `POST /kb/export` + `GET /kb/exports/list?project_id=P` + `GET /kb/exports/download?project_id=P&filename=F` (cách ly tại `docs/kb/<sanitized_project_id>/exports/`).
4. **Pluggable External Tracker Bridge (`TrackerBridgePlugin`)**:
   - Định nghĩa tại `plugins/base.py` (`PluginCategory.TRACKER_BRIDGE`) + built-in adapters (`plugins/builtins/tracker_bridges.py`) dùng `httpx` + `_validate_outbound_url()`: `tracker.openproject`, `tracker.jira`, `tracker.linear`, `tracker.github_issues`, `tracker.gitlab_issues`.
   - Hỗ trợ hai chiều: đẩy ticket từ RCA/UAT Fail **và** nhận webhook (đã xác thực HMAC-SHA256) tự động chuyển `uat_executions.status` từ `fail` sang `retest_ready` kèm `fix_commit_sha`.

---

### 5.3 BA Workspace (`ba-requirements-rtm`)

1. **Requirements & Gherkin AC Registry + Requirement Continuity (`/app/ba/requirements`)**:
   - `GET/POST/PATCH/DELETE /ba/requirements` (bắt buộc `project_id`, hỗ trợ `branch`), `POST /ba/requirements/extract-from-doc` (hỗ trợ từ khóa Gherkin/heuristic đa ngôn ngữ **EN / VI / JA**: `Given/When/Then`, `Cho/Khi/Thì`, `前提/もし/ならば`).
   - **Tính liên tục qua các phiên bản tài liệu (`v1 -> v2`)**: Mỗi requirement lưu cả `unit_index` lẫn `unit_sha256`, kèm lịch sử trong `requirement_revisions` và liên kết `parent_req_id` / `superseded_by` khi tách/gộp yêu cầu.
   - Luồng **Re-anchor / Migrate Links** (`POST /ba/requirements/{req_id}/reanchor`): khi tài liệu lên `v2` làm dịch chuyển vị trí mục hoặc sửa nội dung, UI hiện danh sách requirement bị lệch neo để BA 1-click neo lại sang `(doc_version=v2, new_unit_index, new_unit_sha256)` mà **không mất** bất kỳ `requirement_links` (Code, API, Test, UAT) nào.
2. **Interactive Requirements Traceability Matrix — RTM (`/app/ba/rtm`)**:
   - `GET /ba/rtm?project_id=P&branch=main&filter=all|orphan|untested|drifted|unapproved` và `GET /ba/rtm/export.xlsx?project_id=P&branch=main` (dùng `openpyxl`, trung hòa formula injection).
   - Nhận trạng thái kiểm thử UAT qua interface **`UATStatusProvider`** (tránh phụ thuộc vòng vào `qc-workbench-uat`).
3. **Expanded BA Spec Studio Copilot (`/app/copilot`)**:
   - Giữ tương thích ngược trên `PMDocRequest` (chấp nhận cả `user_id`/`project_id`, `doc_type`/`template_key`, `branch`), mở rộng lên 8+ loại (`brd`, `srs`, `prd`, `user_story`, `gherkin_ac`, `gap_analysis`, `api_contract`, `change_request`, `release_notes`, `adr`, `status_report`, `roadmap`) và hỗ trợ `save_as_doc=true` (tôn trọng `require_doc_approval`).
4. **Pre-Approval Requirement Change Impact Preview**:
   - Gọi `GET /sources/documents/{doc_key}/impact` ngay trong drawer trước khi bấm `Submit for Review` / `Approve`, hiển thị Blast Radius gồm Requirements bị ảnh hưởng, OpenAPI Breaking Changes, Code Symbols và Test Intents cần chạy lại.

---

### 5.4 QC / QA Workbench (`qc-workbench-uat`)

1. **Visual UI cho toàn bộ Backend v3.0 (`/app/qa/workbench`)**:
   - **ETL Importer** (`/v3/etl/ingest` — dùng `defusedxml` cho TestRail XML): kéo-thả `.xlsx`/`.csv`/`.json`/`.xml`/OpenAPI/Datasheet → bảng xem trước Canonical Test Intents.
   - **State/Screen Flow Graph Visualizer** (`/v3/flow-graph`): dựng đồ thị Vis.js có bộ lọc `version_tag` và tooltip dựng bằng DOM nodes an toàn XSS.
   - **AI Test Oracle Judge** (`/v3/oracle/context`): bảng đối chiếu từng Assertion (`PASS`/`FAIL`/`WARN`) với luật tất định được ưu tiên tuyệt đối (LLM không được ghi đè) + banner minh bạch `provider_used` / `fallback_reason`.
   - **Impact Test DAG & UDCP Script Cache Inspector**: bảng nhóm theo precondition và tỷ lệ hit/fallback.
2. **Spec-Diff-to-Testcase Suggestion Engine (`/app/qa/diff-to-tests`)**:
   - `POST /qa/suggest-testcases-from-diff`: sinh bản nháp Canonical Test Intents từ `modified`/`added` units.
   - **Chế độ Zero-Key Deterministic Heuristic Fallback**: trích xuất tự động khối `Given/When/Then` (EN/VI/JA), bảng tham số/điều kiện biên Markdown, và mã lỗi/HTTP status trong section thành test case có cấu trúc; luôn trả kèm `provider_used` (`"heuristic_local"` hoặc tên LLM) & `fallback_reason` để hiển thị banner rõ ràng trên UI.
3. **UAT & Regression Loop + Closed-Loop Defect Tracking (`/app/qa/uat`)**:
   - `GET/POST /qa/uat/cycles`, `GET/POST /qa/uat/cycles/{cycle_id}/executions`, `PATCH /qa/uat/executions/{exec_id}` (yêu cầu `project_id`), `POST /qa/uat/cycles/{cycle_id}/signoff`.
   - **Clone Cycle cho Regression Loop**: `POST /qa/uat/cycles/{cycle_id}/clone` với `mode=retest_failed_and_impacted | carry_passed | full`, tự tăng `retest_count` và nối `parent_cycle_id`.
   - **Closed-Loop Defect Sync-Back**: Khi dev đóng ticket trên OpenProject/Jira/Linear/GitHub, webhook của `TrackerBridgePlugin` cập nhật `uat_executions.status = 'retest_ready'`, gắn `fix_commit_sha`, và đẩy thông báo vào `/notifications/feed` cho QC kiểm thử lại.
4. **RCA Defect Triage Board (`/app/qa/rca`)**:
   - Hợp nhất `v3_rca_incidents` trên `_PROJECT_ROOT_TABLES` (với `severity`, `status`, `resolved_at`, `uat_execution_id`), hiển thị bảng Triage theo trạng thái, liên kết 2 chiều với `uat_executions`, và nút 1-click đẩy ticket qua `TrackerBridgePlugin`.

---

### 5.5 Tech Lead Approval Queue & Client/Executive Portal (`stakeholder-role-portal`)

1. **Tech Lead Architecture & ADR Approval Queue (`/app/docs?view=approvals`)**:
   - Hiển thị tập trung mọi tài liệu `in_review` thuộc `adr`, `architecture`, `api_contract`, `srs`, `prd` kèm **Side-by-Side Diff**, **OpenAPI Breaking-Change Alerts**, **Cross-Source Contract Drifts**, và liên kết **ADR Superseding** (`supersedes_doc_keys`, VD: `ADR-005` đánh dấu thay thế `ADR-002`).
2. **Client / Executive Portal (`/app/portal` — Q3 LOCKED)**:
   - Chỉ hiển thị tài liệu `status='active' AND approval_status IN ('approved','auto_approved')`, Release Notes (`client_summary`), Architecture Deck/Wiki, tiến độ UAT (phân theo tính năng/nhóm), và nút 1-click tải **`GET /portal/release-pack.zip?project_id=P&release_tag=T`** (gói ZIP chứa Approved Specs `.docx`/`.md`, Release Notes, RTM Summary `.xlsx`, và UAT Sign-off Certificate).
   - **Bình luận & Góp ý Khách hàng**: Được gửi bình luận trên tài liệu đã duyệt (`POST .../comments`, server tự ép `visibility='client_visible'`) và góp ý khi phát hiện sai sót (`POST /learning/feedback`, ép `visibility='client_visible'`, vào hàng đợi duyệt nội bộ); ẩn tuyệt đối mọi bình luận/góp ý `internal` ở tầng server.
   - **Client UAT Sign-Off**: Được bấm xác nhận nghiệm thu khách hàng qua `POST /portal/uat/cycles/{cycle_id}/client-signoff` (`client_signoff_status: approved | rejected | conditional`, kèm `client_signoff_notes`), lưu độc lập với `signoff_by` của QC nội bộ và đồng bộ lên PM Release Readiness Gate.
   - Hỗ trợ chuyển ngôn ngữ giao diện gọn nhẹ (`en` / `vi` / `ja`) lưu trong `account_persona_profiles.ui_preferences_json.locale`.

---

### 5.6 Bộ Tự học từ Góp ý & Truy vết Trách nhiệm (`M8: ai-feedback-learning`)

Module `ai-feedback-learning` giải quyết hai bài toán cốt lõi: **(1) Quy trách nhiệm minh bạch** — lưu vết bất biến để bất cứ lúc nào cũng trả lời được *"vấn đề/quy tắc này do ai góp ý, ai phê duyệt, và ai chịu trách nhiệm"*; và **(2) Tự học có kiểm duyệt** — khi AI trả lời sai hoặc thiếu ngữ cảnh nghiệp vụ, góp ý sau khi được duyệt sẽ trở thành tri thức hiệu chỉnh ưu tiên giúp các câu trả lời sau chính xác hơn.

#### A. Luồng Vận hành 5 Bước (Governed Self-Learning & Accountability Loop)
1. **Ghi nhận Góp ý & Gắn Định danh Xác thực (Capture & Accountability)**:
   - Mọi thẻ kết quả AI (`PM Search`, `PM Copilot`, `BA Spec Studio`, `QC AI Oracle`, `QC Diff-to-Testcase`, `Doc Semantic Diff`) gắn sẵn widget nội tuyến (`modules/feedback_widget.js`) có nút **`👍 Chính xác`** (`outcome='helpful'`) và **`👎 Báo sai / Góp ý`** (mở form nhập `feedback_type`, `user_correction_text`, `rationale`, `responsible_owner`, mức độ `severity`).
   - Trên bình luận tài liệu (`document_comments`), người dùng nội bộ có nút 1-click **"Chuyển thành Góp ý / Quy tắc tự học"** (`POST /learning/feedback/from-comment`) giữ nguyên tác giả bình luận ban đầu trong `submitted_by_username` và **kế thừa nguyên vẹn `document_comments.visibility`**.
   - `submitted_by_username`, `submitted_by_persona`, `submitted_by_role` **bắt buộc** lấy từ auth context đã xác thực (không nhận từ payload để chống giả mạo trách nhiệm).
2. **Kiểm duyệt Bắt buộc & Phát hiện Xung đột (Mandatory Approval & Anti-Poisoning)**:
   - Nhất quán với Q1 ("buộc duyệt"): mọi góp ý mới vào trạng thái `pending_review` và **tuyệt đối không** ảnh hưởng đến câu trả lời AI cho tới khi được người duyệt nội bộ (`pm`, `ba`, `tech_lead`, `admin` có quyền `learning:approve`) phê duyệt.
   - Áp dụng `prevent_self_approval=true` (`submitted_by_username != reviewed_by_username`) và chặn hoàn toàn `client` tự duyệt góp ý của chính mình; hỗ trợ ghi đè `visibility` (`internal | client_visible`) khi duyệt để reviewer có thể hạ cấp góp ý của khách hàng xuống `internal` trước khi kích hoạt.
   - **Contradiction Detection**: Trước khi phê duyệt (hỗ trợ `dry_run=true`), hệ thống quét các `learned_knowledge_rules` đang `active` trên cùng dự án (cosine similarity > `0.82` hoặc trùng từ khóa trọng yếu trên cùng `target_doc_key`). Nếu phát hiện xung đột, trả về `conflicts[]` để người duyệt chọn `supersede_rule_ids[]` (gỡ hoàn toàn HSG memory của các quy tắc bị thay thế và tạo chuỗi `superseded_by_rule_id`) hoặc `merge`.
3. **Học 2 Tầng, HSG Quarantine & Giảm Trọng số Tri thức Cũ**:
   - Khi `decision='approve'`:
     1. **Cấp phát `rule_code` an toàn đồng thời**: Cấp mã `LR-001`, `LR-002`... trong khóa cục bộ theo `project_id` + vòng lặp retry khi gặp `IntegrityError`, **cam kết bảng `learned_knowledge_rules` TRƯỚC** khi nhúng vào HSG memory (lưu đầy đủ `target_doc_version`, `target_unit_sha256`, chuỗi quy trách nhiệm, và làm sạch `verified_correction` loại bỏ thẻ đóng XML/ảnh URL ngoài).
     2. **HSG `reflective` Quarantine & SimHash Bypass**: Mở rộng `add_hsg_memory` ([`hsg.py#L598-L641`](file:///Users/macbbook/SourceCodes/Project-Brain/src/projectbrain/memory/hsg.py#L598-L641)) thêm tham số `salience=0.95` override và `skip_simhash_dedup=True` cho quy tắc `M8` để không bao giờ đụng độ `memory_id` với chunk tài liệu thật. Lưu đầy đủ `{rule_id, visibility, scope_type, target_doc_key, target_persona, branch, rule_status}` vào `memories.meta` và **lọc cứng ngay trong `hsg_query()` / `_memory_matches_source_target()`** để truy vấn HSG trực tiếp không bao giờ làm rò rỉ quy tắc `internal` hoặc lệch phạm vi.
     3. Với các chunk cũ nằm trong `source_memory_ids_json` đã gây ra câu trả lời sai: áp dụng **bounded salience decay** (giảm trọng số truy xuất, tuyệt đối không xóa âm thầm). Nếu `feedback_type == 'outdated_doc'` có neo `(doc_key, doc_version, unit_index)`, tự động tạo 1 bình luận nhắc cập nhật trên đúng section tài liệu đó và đẩy cảnh báo lên PM Risk Radar.
     4. Ghi bản ghi nối băm vào `governance_audit_logs`.
4. **Tiêm Ngữ cảnh theo Đối tượng Đích, Nonce Delimiter & Bảo vệ `brain.oracle`**:
   - `LearnedRulesProvider.retrieve_matching_rules(project_id, query, source_id, doc_key, persona, visibility_filter, top_k=5)` dùng tìm kiếm lai (vector + keyword/FTS, chạy 100% offline/zero-key khi không có API key embedding).
   - **Target-Audience Visibility Filtering**: Lọc `LearnedRulesProvider` và `hsg_query` theo **đối tượng nhận đầu ra** — bất kể người gọi là `pm`/`admin`, khi sinh `client_summary` trong `POST /pm/release-notes/generate` hoặc phục vụ `/portal/*` **bắt buộc** truyền `visibility_filter='client_visible'` (cập nhật chữ ký trong `routes/pm.py` & `ai/runtime_settings.py` mang đủ `(project_id, persona, visibility_filter)`).
   - **Randomized Nonce Boundary**: Thay thẻ tĩnh bằng thẻ biên ngẫu nhiên theo từng lần gọi **`<pb_learned_rules_{nonce}>...</pb_learned_rules_{nonce}>`**, gắn nhãn rõ là dữ liệu tham chiếu phi-chỉ-lệnh (`non-authoritative reference data`). Riêng trong `brain.oracle`, quy tắc `M8` **chỉ được dùng cho phần giải thích (`explanation`) và gợi ý khắc phục sau phán quyết** — tuyệt đối không ghi đè phán quyết tất định (`ErrorCodeRule` / HardFault / HTTP 5xx).
   - Mọi câu trả lời AI trả về trường `applied_learned_rules: [{rule_code, contributed_by, persona, approved_by, responsible_owner, approved_at}]` và UI hiển thị **Attribution Badges** bấm xem chi tiết: `[LR-042 · Góp ý: @ba_linh (BA) · Duyệt: @pm_huy · Chịu trách nhiệm: @dev_nam]`.
5. **Chống Spam Đánh giá, Tự động Tái thẩm định khi Tài liệu đổi & Xóa Triệt để HSG (3 Bước)**:
   - **Anti-Denial-of-Learning**: `POST /learning/rules/{rule_id}/rate` ghi nhận phiếu duy nhất cho mỗi `(project_id, rule_id, actor_username)` trong `learned_rule_votes` (một `collaborator` không thể spam `flagged_wrong` 2 lần để tắt quy tắc). Quy tắc chỉ tự động chuyển sang **`needs_revalidation`** khi có **`COUNT(DISTINCT actor_username) >= 2`** người dùng riêng biệt đánh dấu sai **VÀ** đạt ngưỡng tỷ lệ (`error_rate > 0.4` hoặc `distinct_flagging_users >= 2`).
   - **Doc-Anchored Staleness**: Bất cứ khi nào `doc_key` xuất bản `vN+1`, rollback, hoặc archive làm thay đổi/xóa `target_unit_sha256`, mọi quy tắc đang neo vào `target_doc_version` cũ tự động chuyển `needs_revalidation` và bị dọn sạch khỏi HSG.
   - **Full HSG Purge trên cả 3 sự kiện (`revoke`, `needs_revalidation`, `supersede`)**: Bắt buộc chạy đủ **3 bước**: (1) `await store.deleteVectors(mid)`, (2) `q.del_mem(mid)` (chặn `expand_via_waypoints` hồi sinh bản ghi cũ), và (3) `invalidate_source_query_cache(project_id)`. Hồ sơ trong `learned_knowledge_rules` và `governance_audit_logs` vẫn giữ nguyên bất biến để truy vết trách nhiệm.

#### B. REST API Contracts cho M8 (`/learning/*`)

| Method & Path | Parameters / Body | Hành vi & Quyền tối thiểu |
| :--- | :--- | :--- |
| `POST /learning/feedback` | `{project_id, source_id?, branch?, source_surface, feedback_type, severity?, doc_key?, doc_version?, unit_index?, requirement_id?, query_text?, ai_original_answer?, source_memory_ids?, user_correction_text (<=4000), rationale?, responsible_owner?, visibility?}` | Mọi tài khoản đã xác thực (`client` được phép qua `_CLIENT_ALLOWED_WRITE_PATTERNS`, ép `visibility='client_visible'` và strip `requirement_id`/`source_memory_ids`); luôn vào `pending_review` |
| `POST /learning/feedback/from-comment` | `{project_id, comment_id, feedback_type, responsible_owner?, rationale?}` | `collaborator+` — giữ nguyên tác giả & kế thừa `document_comments.visibility` |
| `GET /learning/feedback` | `project_id`, `status?`, `submitted_by?`, `responsible_owner?`, `doc_key?`, `feedback_type?` | `reader` (`client` bị lọc cứng `visibility='client_visible'`) |
| `POST /learning/feedback/{feedback_id}/review` | `{project_id, decision: approve\|reject\|needs_info, dry_run=false, verified_correction?, trigger_pattern?, target_doc_key?, target_persona?, visibility?, responsible_owner?, scope_type?, supersede_rule_ids?, review_notes?}` | `collaborator` có `learning:approve`; `trigger_pattern` mặc định suy xuất tất định từ `query_text` nếu bỏ trống; cho phép hạ `visibility` xuống `internal`; chặn self-approval & seed token |
| `GET /learning/rules` | `project_id`, `status=active`, `doc_key?`, `contributed_by?`, `responsible_owner?`, `q?` | `reader` (`client` bị lọc cứng `status='active' AND visibility='client_visible'`) |
| `POST /learning/rules/{rule_id}/rate` | `{project_id, outcome: helpful\|flagged_wrong, source_surface?, notes?}` | `collaborator+` (chặn `portal:only`) — 1 phiếu duy nhất mỗi user (`learned_rule_votes`), kích hoạt `needs_revalidation` + Full HSG Purge khi `>= 2` user độc lập báo sai & vượt ngưỡng |
| `POST /learning/rules/{rule_id}/revoke` | `{project_id, reason}` *(bắt buộc `project_id`)* | `collaborator` có `learning:approve` — Full HSG Purge (3 bước) + lưu audit |
| `GET /learning/attribution` | `project_id`, `doc_key?`, `req_code?`, `rule_code?`, `username?`, `format=json\|csv\|xlsx` | `reader` (chặn `portal:only`) — Ma trận Quy trách nhiệm, chống formula injection khi xuất CSV/XLSX |

---

### 5.7 Kiến trúc Frontend Modular SPA & `PBWorkbench` Bridge

Để tách sạch mã mới khỏi tệp `static/app.js` (8.317 dòng) mà không cần Node.js/Vite bundler:
1. Chuyển thẻ nạp trong `static/index.html` sang `<script type="module" src="/static/app.js"></script>` và nạp `static/vendor/dompurify.min.js`.
2. Tạo **`static/modules/workbench_bridge.js`** xuất đối tượng dùng chung `window.PBWorkbench`:
   - `apiFetch(url, options)` (dùng `credentials: 'same-origin'` với `HttpOnly` cookie, tự xử lý lỗi 401/403/409 và `correlation_id`)
   - `getContext()` / `subscribeContext(cb)` (`{projectId, sourceId, branch}`)
   - `getAccount()` / `hasCapability(cap)`
   - `showToast(msg, type)` / `confirmAction(opts)`
   - `escapeHTML(val)` (tái sử dụng đúng tên hàm tại [`app.js#L8273`](file:///Users/macbbook/SourceCodes/Project-Brain/src/projectbrain/server/static/app.js#L8273)) & `renderSafeMarkdown(md)`
   - `registerRoutes(routeDefs)` tích hợp trực tiếp vào `normalizePathname` ([`app.js#L698`](file:///Users/macbbook/SourceCodes/Project-Brain/src/projectbrain/server/static/app.js#L698)).
3. **Danh sách Route SPA mở rộng**: `/app/docs`, `/app/ba/requirements`, `/app/ba/rtm`, `/app/copilot`, `/app/pm/release-gate`, `/app/pm/release-notes`, `/app/qa/workbench` (alias `/app/platform/qa`), `/app/qa/uat`, `/app/qa/rca`, **`/app/learning`** (3 sub-tab: *Review Queue*, *Learned Rules Registry*, *Accountability & Attribution Ledger*), `/app/portal`.
4. **Inline Feedback Widget (`modules/feedback_widget.js`)**: Gắn tái sử dụng lên mọi thẻ phản hồi AI (`PM Search`, `PM Copilot`, `Spec Studio`, `QC Oracle`, `Diff-to-Tests`, `Doc Semantic Diff`) để hiển thị Attribution Badges + nút `👍` / `👎 Báo sai & Dạy lại AI` (**tự động ẩn nút `👍` / `/rate` khi `portal:only` hoạt động**, chỉ giữ `👎 Báo sai / Góp ý` → `POST /learning/feedback`).

---

## 6. Core Spec-Driven Development Sections

### 6.1 Tech Stack (Verified from `pyproject.toml`)
- **Backend**: Python 3.10+, FastAPI, Uvicorn, Pydantic v2, `psycopg2-binary>=2.9.0`, `sqlite3`, `httpx`, `mcp>=1.2.0,<2.0.0`, `openpyxl>=3.1.0`, `python-docx>=1.1.0`, `pdfplumber>=0.11.0`, `python-pptx>=1.0.0`, `networkx>=3.0`, `graphifyy>=0.3.28` (+ `defusedxml` cho XML ETL an toàn).
- **Frontend**: Vanilla HTML5/CSS3/ES Modules + Vis.js + Font Awesome 6 + vendored `DOMPurify` (chạy trực tiếp qua FastAPI `StaticFiles`, không build step Node.js).
- **Testing**: `pytest` (`testpaths = ["tests"]`, `pythonpath = ["src"]`) + FastAPI `TestClient`.

### 6.2 Commands
```bash
pip install -e .
python -m projectbrain.main serve
python -m projectbrain.main mcp
pytest -v
pytest tests/test_doc_versioning_v2.py tests/test_doc_governance.py tests/test_ba_requirements_rtm.py tests/test_qc_uat_workbench.py tests/test_pm_release_readiness.py tests/test_ai_feedback_learning.py tests/test_persona_rbac.py tests/test_security_dms_v2.py -v
python -m projectbrain.main list-docs my-project --branch main
python -m projectbrain.main doc-diff my-project payment_srs --from v1 --to v2 --source-id __shared__ --unified
python -m projectbrain.main doc-rollback my-project payment_srs --to-version v1 --reason "Revert breaking rule"
python -m projectbrain.main sync-docs my-project ./docs/specs --branch main --scope project_shared
python -m projectbrain.main release-readiness my-project --release-tag release-v3.1.0 --json
python -m projectbrain.main feedback-list my-project --status pending_review
python -m projectbrain.main learning-rules my-project --status active
python -m projectbrain.main learning-attribution my-project --doc-key payment_srs
```

### 6.3 Project Structure (Exact New & Modified Files)
```text
src/projectbrain/
├── migrations/
│   └── 014_doc_versioning_v2_and_stakeholders.sql   # [NEW] Master + Project-Root ANSI SQLite/PG DDL
├── core/
│   ├── db.py                                        # [MOD] quote-aware translate_query(), _MASTER_ONLY_TABLES, _PROJECT_ROOT_TABLES, skip non-root fanout
│   ├── tenant_manager.py                            # [MOD] _TENANT_COMMON_STATEMENTS, _ROOT_ONLY_STATEMENTS, _create_pg_views_for_branch, _ensure_doc_v2_columns_on_conn, _ensure_v2_project_root_tables_on_conn, analyze_cross_source_impact()
│   └── security.py                                  # [NEW] _validate_outbound_url (SSRF), magic-byte/ZIP-bomb validator, HMAC webhook verifier, secret encrypt/decrypt, formula-injection sanitizer
├── graphify_engine/
│   ├── doc_versioning.py                            # [MOD] ANSI ON CONFLICT, source_id filtering, content/download/diff/rollback/upload-batch/search-history/archive/restore/promote_branch_documents (pre-graph-drop)
│   ├── doc_governance.py                            # [NEW] Lifecycle state matrix, project_governance_policies, reviews, comments (visibility), baselines + compare, hash-chained governance_audit_logs, templates, notifications feed
│   ├── ba_rtm.py                                    # [NEW] Requirements + revisions + re-anchor, analyze_document_version_impact (+ OpenAPI diff), RTM + openpyxl export
│   ├── qc_uat.py                                    # [NEW] UAT cycles + clone + executions + QC/Client signoff, UATStatusProvider, diff-to-testcase (LLM + EN/VI/JA heuristic fallback)
│   ├── ai_learning.py                               # [NEW] M8 Self-Learning & Accountability Engine (feedback capture, conflict check, dual-layer HSG reflective + negative salience decay, LearnedRulesProvider, effectiveness/auto-revalidation, attribution matrix)
│   ├── pm_release.py                                # [NEW] Release Gate (P0..P3 + QC/Client signoff + trend), release_waivers, Auto Release Notes (client_summary), Risk Radar
│   └── kb_linker.py                                 # [MOD] inject store + source_id on trace_code_and_docs()
├── memory/
│   └── hsg.py                                       # [MOD] thêm salience override & skip_simhash_dedup=True trong add_hsg_memory, lọc metadata quy tắc M8 trong hsg_query() / _memory_matches_source_target()
├── ai/
│   ├── runtime_settings.py                          # [MOD] tích hợp LearnedRulesProvider (<pb_learned_rules_{nonce}> + target-audience visibility_filter + applied_learned_rules) vào run_rag_chat & run_pm_doc_generation
│   └── mcp.py                                       # [MOD] fix source_id + ToolAnnotations + 9 new MCP tools (gồm 3 tools M8)
├── plugins/
│   ├── base.py                                      # [MOD] PluginCategory.TRACKER_BRIDGE, TrackerBridgePlugin ABC
│   └── builtins/
│       ├── tracker_bridges.py                       # [NEW] OpenProject, Jira, Linear, GitHub, GitLab adapters + webhook handler
│       └── brain_rca.py                             # [MOD] unify v3_rca_incidents onto core.db.db (_PROJECT_ROOT_TABLES) + severity/status/resolved_at/uat_execution_id
├── server/
│   ├── api.py                                       # [MOD] narrow /docs/ Swagger exemption, update is_self_service_auth_route (#L843) for /auth/me/active-persona, add _PROTECTED_REST_PREFIXES (incl. /learning), default-deny portal:only + _CLIENT_ALLOWED_WRITE_PATTERNS on REST+MCP, ContextVar propagation, CSP/security headers, HttpOnly cookie, _WRITE_TOOL_KEYWORDS
│   └── routes/
│       ├── auth.py                                  # [MOD] PUT /auth/personas/{username} (admin), POST /auth/me/active-persona (self), cascade delete persona, seed-token flag
│       ├── sources.py                               # [MOD] fix parse_tenant_spec & source_id, /content, /download, /rollback, /upload-batch, /search-history, PATCH/DELETE/restore
│       ├── docs_governance.py                       # [NEW] /sources/documents/.../transition, /comments, /audit, /dms/baselines/*, /dms/templates, /dms/governance-policy, /notifications/feed
│       ├── ba.py                                    # [NEW] /ba/requirements/*, /ba/rtm, /ba/rtm/export.xlsx, /sources/documents/{doc_key}/impact
│       ├── qa_uat.py                                # [NEW] /qa/uat/*, /qa/suggest-testcases-from-diff, /qa/rca/*
│       ├── learning.py                              # [NEW] /learning/feedback*, /learning/rules*, /learning/attribution
│       ├── pm.py                                    # [MOD] backward-compat PMDocRequest (8+ types + save_as_doc), /pm/release-readiness, /pm/release-readiness/waive, /pm/release-notes/generate, /pm/risk-radar
│       ├── kb.py                                    # [MOD] /kb/exports/list & /kb/exports/download (per-project path jail)
│       ├── portal.py                                # [NEW] /portal/summary, /portal/release-pack.zip, /portal/uat/cycles/{cycle_id}/client-signoff
│       └── graphify.py                              # [MOD] PromoteRequest(source_id, include_documents, dry_run) running promote_branch_documents BEFORE graph drop with compensating rollback
│   └── static/
│       ├── index.html, style.css, app.js            # [MOD] type="module", Persona Switcher, new SPA tabs & routes (incl. /app/learning)
│       ├── vendor/dompurify.min.js                  # [NEW] Vendored DOMPurify
│       └── modules/                                 # [NEW] workbench_bridge.js, persona_nav.js, doc_hub.js, doc_diff_viewer.js, ba_workspace.js, ba_rtm.js, spec_studio.js, qc_workbench.js, qc_uat.js, qc_rca.js, pm_release_hub.js, client_portal.js, learning_hub.js, feedback_widget.js
└── main.py                                          # [MOD] 10 new CLI commands
```

### 6.4 Code Style (Canonical Repo Patterns)
- **Backend Route**: Luôn gọi `_check_read_only()`, kiểm tra `_require_capability(request, min_role=..., capability=..., project_id=...)`, xác thực regex `doc_key`/`version`, trả `409 Conflict` khi đụng phiên bản/lock, dùng SQL `?` với ANSI `ON CONFLICT (...) DO UPDATE`, offload tác vụ CPU (`difflib`, `python-docx`) qua `asyncio.to_thread()`.
- **Frontend ES Module**: Nhập tiện ích qua `window.PBWorkbench` / `./workbench_bridge.js`, luôn dùng `escapeHTML()` hoặc `renderSafeMarkdown()` (DOMPurify), tuyệt đối không chèn HTML thô vào tooltip Vis.js hay `innerHTML`.

### 6.5 Testing Strategy
- **Unit & Algorithm Tests**: Rollback (0 OCR, smart vector reuse), state matrix transitions (draft không lọt RAG, baseline frozen chặn archive, Q1 mandatory approval + legacy unauthenticated compat guard), `promote_branch_documents` trước graph drop + compensating rollback, OpenAPI breaking-change detector, Release Gate `P0..P3` + Dual Sign-Off + Waivers, EN/VI/JA heuristic fallback, và M8 (`test_ai_feedback_learning.py`: conflict detection, dual-layer HSG reflective + negative salience decay, zero-key retrieval injection, auto-revalidation khi `re_reported_errors >= 2`, instant revoke).
- **Multi-DB & Migration Tests**: Áp dụng Migration `014` + `_ensure_doc_v2_columns_on_conn` + `_ensure_v2_project_root_tables_on_conn` trên SQLite sạch & SQLite v3.0 nâng cấp; kiểm thử `UNIQUE(project_id, source_id, branch, doc_key, version)` không đụng độ `__default__` vs `__shared__`; kiểm tra DDL không chứa cú pháp SQLite-only và PG view đặt cột mới sau `resolved_tier`.
- **Security & RBAC Tests (`test_security_dms_v2.py`)**: Kiểm tra `/dms/*` yêu cầu auth, `portal:only` bị chặn 403 trên REST & MCP (draft, plugins, audit, impact, internal comments), cross-tenant `project_id` mismatch bị 403, self-approval & default seed token bị 403, ZIP bomb & path traversal bị 400, SSRF private IP bị chặn, webhook HMAC sai/hết hạn bị 401, `.xlsx` formula injection được escape `'`, và chuỗi `governance_audit_logs` xác minh `chain_valid == True`.
- **Regression & Coverage**: 100% **228+ baseline tests** xanh; >= 85% coverage trên toàn bộ module backend mới.

### 6.6 Boundaries
- **Always**: Bảo toàn tương thích ngược với 228+ tests, dữ liệu `009..013`, API/MCP cũ; dùng ANSI `ON CONFLICT`; chạy kiểm tra path jail, magic bytes, SSRF, HMAC, và `escapeHTML`/`DOMPurify`; ghi `governance_audit_logs` nối băm cho mọi hành động quản trị.
- **Ask First**: Thêm package Python ngoài `defusedxml` vào `pyproject.toml`; đồng bộ blob lên MinIO/S3 sớm hơn `v3.2`; mở `PB_ALLOW_PRIVATE_TRACKER_URLS`.
- **Never**: Không dùng React/Next.js/Node bundler cho Web UI `:8080`; không gắn route ứng dụng dưới `/docs/*`; không ghi `draft` vào RAG/GraphStore sống và không tiêm góp ý `pending_review` vào câu trả lời AI; không xóa vật lý phiên bản đã archive/rollback hay hồ sơ góp ý; không rò rỉ secret/stacktrace ra response; không xóa test cũ bị fail.

---

## 7. Acceptance Criteria (`AC-*`) & Backward Compatibility Contracts

### 7.1 Document Version Management v2 (`AC-DMS-01` .. `AC-DMS-09`)
- **`AC-DMS-01` (Paginated Content & Safe Download)**: `GET .../versions/{version}/content?unit_offset=0&unit_limit=50` trả HTTP 200 với đầy đủ `markdown_content` và phân trang `units[]`; `/download?format=original|md|docx` trả tệp hợp lệ (DOCX có trang bìa + bảng lịch sử phiên bản) kèm `Content-Disposition: attachment`, `X-Content-Type-Options: nosniff`, `CSP: sandbox`.
- **`AC-DMS-02` (Source-Scoped Multi-Tenant Versions & Rich Diff)**: Tài liệu cùng `doc_key` & `version` ở `__default__` và `__shared__` không đụng độ `UNIQUE` và không che khuất nhau trên PG overlay view; `/versions` & `/diff` (REST + MCP) lọc đúng theo `source_id`, trả metadata-only khi `include_content=false` và trả `from_markdown`/`to_markdown`/`unified_diff` khi bật cờ.
- **`AC-DMS-03` (Zero-ReOCR Rollback & Smart Vector Reuse)**: `POST .../rollback` từ `v2` về `v1` tạo `v3` với `rollback_from_version="v1"`, **0 lần gọi OCR** (dùng lại `document_units.markdown_text`), **0 lần gọi embedding** cho các unit còn vector trong active/lineage/vector-cache (chỉ re-embed cục bộ các unit bị hard-delete trước đó), tìm `target_version` dọc branch lineage, không supersede `active` khi `activate=false`, và ghi 1 bản ghi hash-chained vào `governance_audit_logs`.
- **`AC-DMS-04` (Immutability, Optimistic Lock, Metadata & Baseline-Protected Archive)**: Upload trùng `doc_version` hoặc sai `expected_parent_version`/`expected_state` trả `409 Conflict`; `archive` trên phiên bản đang ghim trong baseline `frozen`/`released` trả `409 Conflict`; `archive` xóa active vectors & graph nodes; `restore` đưa về `status='draft'` (chưa đánh chỉ mục lại cho đến khi `Publish`).
- **`AC-DMS-05` (Draft-Isolated Lifecycle & Visibility-Scoped Comments)**: Tài liệu `draft`/`in_review`/`approved` **tuyệt đối không xuất hiện** trong kết quả RAG `/memory/search` hay GraphStore cho tới khi `Publish` (`approved -> active`); `document_comments` hỗ trợ `visibility=internal|client_visible` và lọc cứng phía server cho `client`.
- **`AC-DMS-06` (Release Baselines & CR Compare)**: `POST /dms/baselines` + `freeze` khóa bất biến danh sách phiên bản (sửa sau freeze trả `409`); `GET /dms/baselines/compare?base_tag=B1&target_tag=B2` trả đầy đủ Scope Creep / CR Delta Report (`added_docs`, `removed_docs`, `changed_docs`).
- **`AC-DMS-07` (Pre-Drop Branch Document Promotion & Dry-Run)**: `POST /graphify/promote` hỗ trợ `dry_run=true`, chạy `promote_branch_documents()` **trước** `GraphStore.promote_branch_to_root()`, promote tài liệu + `requirements` approved sang nhánh đích, dọn vectors bị supersede trên nhánh đích, và hoàn tác nguyên tử nếu graph promotion lỗi.
- **`AC-DMS-08` (Batch Upload, History Search, Multilingual & Pinning)**: `POST /sources/upload-batch` & CLI `sync-docs` nạp nhiều file/ZIP an toàn; `GET /sources/documents/search-history` tìm xuyên phiên bản; `language`/`translation_source_ref` phát hiện bản dịch lỗi thời; `master_shared_doc_bindings.resolution_mode` hỗ trợ `latest_approved`/`pinned_version`/`baseline`.
- **`AC-DMS-09` (Modular Document Hub UI)**: `/app/docs` hoạt động qua `modules/workbench_bridge.js` (`<script type="module">`), hỗ trợ cây thư mục, xem trước Markdown an toàn XSS, Diff Viewer (kể cả chéo branch/source), Upload New Version prefill, Trash/Restore, Pinning Selector, và Rollback/Approve.

### 7.2 Security, RBAC & Compliance (`AC-SEC-01` .. `AC-SEC-06`)
- **`AC-SEC-01` (No `/docs/*` Auth Bypass & `_CLIENT_ALLOWED_WRITE_PATTERNS`)**: `/dms/*`, `/ba/*`, `/qa/*`, `/portal/*`, `/learning/*` đều yêu cầu xác thực; Swagger chỉ miễn trừ đúng 4 path chuẩn; tài khoản `client` (`portal:only`) chỉ gọi được các GET được phép (gồm `GET /learning/rules` `client_visible`, approved `/versions` & `/diff`; **bị chặn `/kb/exports/*`**) và đúng 3 POST trong `_CLIENT_ALLOWED_WRITE_PATTERNS` (`comments`, `learning/feedback`, `portal/uat/.../client-signoff` có giới hạn ký tự, rate-limit, kiểm tra `parent_comment_id` và `409 Conflict` khi ký đè), bị chặn `403` trên REST & MCP đối với `/plugins/*`, `/pm/ai-settings`, `/master/topology`, `/audit`, `/impact`, `/learning/feedback/*/review`, `/learning/rules/*/rate`, tài liệu `draft`, và bình luận `internal`.
- **`AC-SEC-02` (Cross-Tenant & Persona Privilege Isolation)**: Mọi route theo ID đều kiểm tra `WHERE id = ? AND project_id = ?` và `is_project_allowed()`; `POST /auth/me/active-persona` từ chối chuyển sang persona ngoài `allowed_personas_json`; `PUT /auth/personas/{username}` từ chối non-admin (`403`); `pb_pat_*` bị ràng buộc theo `role_scope`.
- **`AC-SEC-03` (Governance Integrity)**: Tự phê duyệt tài liệu do chính mình tạo (`created_by_username` từ auth context) bị chặn `403` khi `prevent_self_approval=true`; ký duyệt/signoff/waive bằng default seed token (`has_default_token=true`) bị chặn `403`; `governance_audit_logs` duy trì chuỗi `prev_hash -> entry_hash` hợp lệ (`chain_valid == True`).
- **`AC-SEC-04` (Upload, Path Jail & Formula Injection Defense)**: Từ chối `400` với `doc_key`/`version` sai regex, magic bytes không khớp, ZIP bomb (>100 MB hoặc >20:1), XXE XML (`defusedxml`), và path traversal/symlink trên `/download` & `/kb/exports/download`; xuất `.xlsx` trung hòa mọi ô bắt đầu bằng `=`, `+`, `-`, `@`.
- **`AC-SEC-05` (SSRF, HMAC Webhooks & Secret Encryption)**: `TrackerBridgePlugin` chặn private IP/IMDS (`169.254.169.254`) & redirect mặc định; webhook từ chối `401` khi sai chữ ký HMAC-SHA256 hoặc quá cửa sổ 300s/trùng nonce; cấu hình nhạy cảm được mã hóa và che dấu trong mọi API response.
- **`AC-SEC-06` (Frontend XSS, Session & Prompt Injection Defense)**: Markdown render qua `DOMPurify` chặn `<script>` & `javascript:` URLs; Vis.js tooltip dùng DOM nodes; phiên Web UI dùng cookie `HttpOnly; SameSite=Lax` (không lộ token trên URL); luật tất định của AI Oracle không thể bị prompt injection trong tài liệu ghi đè.

### 7.3 PM Release Intelligence (`AC-PM-01` .. `AC-PM-04`)
- **`AC-PM-01` (Segmented Release Gate & Governed Waivers)**: `GET /pm/release-readiness` trả điểm 0–100, phân tầng `P0..P3` + `blocked_pct`, `trend_delta` so với `previous_release_tag`; `POST /pm/release-readiness/waive` (yêu cầu ký kép cho `critical`) chuyển `NO_GO` sang `GO (With N Waivers)` cho đến khi hết hạn `expires_at`.
- **`AC-PM-02` (Auto Release Notes & Client Summary)**: `POST /pm/release-notes/generate` sinh cả bản kỹ thuật và `client_summary`, lưu được thành phiên bản `doc_role="release_notes"` (tôn trọng `require_doc_approval`).
- **`AC-PM-03` (Project-Jailed Office Export UI)**: `/kb/exports/list` & `/kb/exports/download` cách ly theo `docs/kb/<sanitized_project_id>/exports/` và tải trực tiếp `.docx`/`.xlsx`/`.pptx` trên Web UI.
- **`AC-PM-04` (Bidirectional `TrackerBridgePlugin`)**: `PluginRegistry` đăng ký đủ 5 adapters (`openproject`, `jira`, `linear`, `github_issues`, `gitlab_issues`), đẩy ticket từ RCA/UAT và nhận webhook HMAC sync-back đổi `uat_executions.status = 'retest_ready'`.

### 7.4 BA Workspace & RTM (`AC-BA-01` .. `AC-BA-04`)
- **`AC-BA-01` (Requirement Continuity & Re-Anchor)**: `requirements` lưu `(unit_index, unit_sha256)`, tạo bản ghi `requirement_revisions`, và `POST /ba/requirements/{id}/reanchor` giữ nguyên toàn bộ `requirement_links` khi tài liệu lên `v2`.
- **`AC-BA-02` (Interactive RTM & Sanitized Excel Export)**: `GET /ba/rtm` phân loại chính xác `Covered`/`Orphan`/`Untested`/`Drifted` (tích hợp `UATStatusProvider`); `GET /ba/rtm/export.xlsx` sinh file hợp lệ (>= 2 sheets) đã chống formula injection.
- **`AC-BA-03` (Expanded Spec Studio Copilot)**: `POST /pm/generate-doc` tương thích ngược `user_id`/`project_id` và `doc_type`/`template_key`, hỗ trợ 8+ mẫu từ `document_templates` (Master DB) và `save_as_doc=true`.
- **`AC-BA-04` (Doc Impact & OpenAPI Breaking-Change Preview)**: `GET /sources/documents/{doc_key}/impact` phát hiện breaking changes cấu trúc OpenAPI, gọi `tenant_manager.analyze_cross_source_impact()` và nạp subgraph đúng 1 lần; hiển thị Pre-Approval Preview trên UI.

### 7.5 QC / QA Workbench & UAT (`AC-QC-01` .. `AC-QC-04`)
- **`AC-QC-01` (Visual v3.0 QA UI)**: `/app/qa/workbench` hiển thị giao diện trực quan (không raw JSON `<pre>`) cho ETL Importer, Vis.js Flow Graph, AI Oracle Judge, và Test DAG / Script Cache.
- **`AC-QC-02` (Diff-to-Testcase & Deterministic Fallback)**: `POST /qa/suggest-testcases-from-diff` hoạt động ở cả chế độ LLM lẫn zero-key heuristic fallback (EN/VI/JA) và luôn trả `provider_used` + `fallback_reason`.
- **`AC-QC-03` (UAT Regression Loop & Sign-Off)**: `POST /qa/uat/cycles/{id}/clone` nhân bản đúng theo `mode=retest_failed_and_impacted|carry_passed|full` kèm tăng `retest_count`; `signoff` phản ánh trực tiếp vào Release Gate.
- **`AC-QC-04` (Unified RCA Triage Board)**: `v3_rca_incidents` hợp nhất trên `_PROJECT_ROOT_TABLES` với `severity`/`status`/`resolved_at`/`uat_execution_id`, hiển thị Triage Board và đẩy 1-click sang `TrackerBridgePlugin`.

### 7.6 Role-Based Stakeholder Portal & Parity (`AC-ROLE-01` .. `AC-ROLE-03`)
- **`AC-ROLE-01` (Client Portal, Client UAT Sign-Off & 1-Click Release Pack)**: `/app/portal` hiển thị sạch Approved Docs, Release Notes (`client_summary`), tiến độ UAT, hỗ trợ i18n `en`/`vi`/`ja`, cho phép `client` gửi bình luận `client_visible`, gửi góp ý AI (`visibility='client_visible'`), bấm `POST /portal/uat/cycles/{id}/client-signoff` (phản ánh song song với QC Sign-off trong Release Gate), và tải 1-click `GET /portal/release-pack.zip`.
- **`AC-ROLE-02` (Tech Lead Queue & ADR Superseding)**: Hàng đợi duyệt hiển thị tài liệu kiến trúc/API `in_review`, Cross-Source Drifts, và liên kết `supersedes_doc_keys` giữa các ADR; Persona Switcher chỉ cho phép đổi trong `allowed_personas_json`.
- **`AC-ROLE-03` (CLI & MCP Parity)**: Toàn bộ 10 lệnh CLI mới và 9 MCP tools mới (kèm `source_id` cho 2 tools cũ) chạy ổn định ở cả local và remote HTTP.

### 7.7 AI Self-Learning Feedback & Accountability Engine (`AC-LEARN-01` .. `AC-LEARN-05`)
- **`AC-LEARN-01` (End-to-End Capture & Immutable Attribution)**: Gửi góp ý qua `POST /learning/feedback` (từ mọi AI surface hoặc từ comment qua `/from-comment` kế thừa `visibility`) lưu đầy đủ snapshot câu hỏi/câu trả lời AI sai, phần sửa của người dùng, `responsible_owner`, và lấy cứng `submitted_by_username`/`persona`/`role` từ auth context (không thể giả mạo qua payload; `client` bị strip `requirement_id`/`source_memory_ids` và ép `visibility='client_visible'`).
- **`AC-LEARN-02` (Mandatory Approval, Conflict Detection, Audience Isolation & Anti-Poisoning)**: Góp ý `pending_review` và góp ý chưa duyệt từ `client` **tuyệt đối không** xuất hiện trong `<pb_learned_rules_{nonce}>` hoặc `hsg_query()` trực tiếp; tự duyệt bị chặn `403`; khi sinh `client_summary` dù caller là `pm`/`admin`, quy tắc `internal` bị lọc bỏ hoàn toàn; khi xung đột, `/review` trả `conflicts[]` và khi `supersede_rule_ids[]` sẽ thực hiện Full HSG Purge trên các quy tắc bị thay thế; quy tắc `M8` không bao giờ ghi đè phán quyết tất định trong `brain.oracle`.
- **`AC-LEARN-03` (Dual-Layer Self-Learning, SimHash Isolation & Doc Staleness)**: Sau khi duyệt thành `LR-xxx` (cấp mã an toàn đồng thời trước khi ghi HSG), quy tắc được ghi vào `learned_knowledge_rules` + HSG `reflective` với `salience=0.95` & `skip_simhash_dedup=True` (không đụng `memory_id` chunk tài liệu); lần truy vấn lặp lại trên cả LLM lẫn zero-key Local RAG đều cải thiện câu trả lời và trả `applied_learned_rules`; khi `target_doc_key` lên `vN+1`/rollback/archive làm đổi `target_unit_sha256`, quy tắc tự chuyển `needs_revalidation` và bị xóa khỏi HSG.
- **`AC-LEARN-04` (Accountability / Blame Traceability & Supersede Chain)**: `GET /learning/attribution` (hỗ trợ xuất CSV/XLSX đã chống formula injection) và MCP tool `projectbrain_trace_feedback_attribution` truy xuất chính xác chuỗi ai góp ý, ai phê duyệt, ai chịu trách nhiệm và toàn bộ lịch sử `superseded_by_rule_id` theo `doc_key`/`req_code`/`rule_code`/`username`.
- **`AC-LEARN-05` (Anti-Spam Effectiveness, Auto-Revalidation & 3-Step Full Purge)**: `POST /learning/rules/{id}/rate` chống trùng lặp theo `(project_id, rule_id, actor_username)` (`learned_rule_votes`, ẩn trên `portal:only`), chỉ tự động chuyển `needs_revalidation` khi `COUNT(DISTINCT actor_username) >= 2` và đạt ngưỡng tỷ lệ lỗi; cả `revoke`, `needs_revalidation`, và `supersede` đều thực hiện đủ 3 bước (`deleteVectors` + `q.del_mem` + `invalidate_source_query_cache`) và ghi bản ghi nối băm vào `governance_audit_logs`.

### 7.8 Hợp đồng Tương thích ngược (Backward Compatibility Guarantees)
1. **228+ baseline tests** hiện có vượt qua 100% không sửa xóa test cũ (bao gồm bảo vệ Q1 legacy unauthenticated upload khi `PB_REQUIRE_REST_AUTH=false`, chưa đặt `PB_REQUIRE_DOC_APPROVAL`, và chưa có dòng `project_governance_policies`).
2. **Dữ liệu `009..013`** nâng cấp tự động qua `_ensure_doc_v2_columns_on_conn` & `_ensure_v2_project_root_tables_on_conn` với giá trị mặc định an toàn (`approval_status='auto_approved'`, `folder_path='/'`, `language='en'`).
3. **API & MCP cũ** không truyền tham số mới giữ nguyên cấu trúc response tương thích; **IAM tokens** cũ (`pb_tok_*`, `pb_pat_*`) tiếp tục hoạt động bình thường.

---

## 8. Locked Decisions & Assumptions (All Open Questions Resolved)

### 8.1 Các Quyết định đã Khóa (User-Confirmed Decisions `Q1..Q5`) & Giả định
1. **[LOCKED — Q1] Chính sách Phê duyệt Bắt buộc ("buộc duyệt")**: Bật mặc định `require_doc_approval=true` cho mọi tài liệu quản trị & dùng chung (`scope="project_shared"` và `prd`/`srs`/`brd`/`spec`/`adr`/`architecture`/`api_contract`/`release_notes`/`test_plan`) trên dự án mới khởi tạo (khi có auth/env), Web UI (`auth_method == "session"`), và môi trường bật auth; giữ Backward Compatibility Guard cho bài test cũ chạy không auth. Áp dụng tương tự cho `M8` (mọi góp ý tự học bắt buộc qua duyệt).
2. **[LOCKED — Q2] Lưu trữ File gốc Cục bộ trên Server**: Toàn bộ `raw_blob_path` lưu cục bộ trong `.projectbrain/doc_blobs/<sanitized_project_id>/` với path jail & hạn mức `PB_MAX_PROJECT_BLOB_MB` cho `v3.1.0`; đồng bộ MinIO/S3 (`ArtifactStorePlugin`) dời sang `v3.2`.
3. **[LOCKED — Q3] Quyền Khách hàng trên Portal**: Tài khoản `client` (`role=reader`, `portal:only`) được phép: (a) xem tài liệu đã duyệt & tải `release-pack.zip`, (b) gửi bình luận tài liệu (`visibility='client_visible'`) & gửi góp ý AI (`visibility='client_visible'`), và (c) bấm **Client UAT Sign-off** (`POST /portal/uat/cycles/{cycle_id}/client-signoff`), quản lý chặt qua `_CLIENT_ALLOWED_WRITE_PATTERNS`.
4. **[LOCKED — Q4] Ánh xạ Tài khoản `reader` cũ theo Phương án A (Least Privilege)**: Mọi tài khoản `reader` chưa được gán `account_persona_profiles` mặc định ánh xạ sang **`client` (`portal:only`)** — vào thẳng `/app/portal`, chỉ thấy tài liệu đã duyệt và ẩn hoàn toàn code/draft/bình luận nội bộ; các nhân sự nội bộ read-only cần xem kỹ thuật sẽ được Admin gán tường minh persona (`developer`/`pm`/`ba`/`qc`) trong màn hình IAM.
5. **[LOCKED — Q5] Phạm vi Triển khai Trọn bộ `v3.1.0`**: Triển khai đầy đủ toàn bộ **8 modules (`M1..M8`)** qua 3 Waves trong kế hoạch tổng thể `v3.1.0` (không cắt sang `v3.2`).
6. **Giả định kỹ thuật giữ nguyên**: Web SPA dùng Vanilla ES Modules + Vis.js + vendored `DOMPurify` (không Node.js build step); mọi tính năng AI (bao gồm M8 Retrieval Injection) đều có chế độ zero-key Local Fallback hỗ trợ EN/VI/JA.

### 8.2 Open Questions
- *Không còn câu hỏi mở nào (`0 open questions`) — Đặc tả đã sẵn sàng bước sang Stage 2 (`/pb-plan`).*

---

## 9. Revision History & Audit Resolution Log

| Phiên bản | Ngày | Tổng hợp Thay đổi |
| :--- | :--- | :--- |
| `v1.0` | `2026-12-15` | Bản đặc tả ban đầu: Capability Map 7 modules, Migration `014`, DMS v2, PM/BA/QC/Portal, 23 ACs. |
| `v1.1` | `2026-12-15` | **Hardened after 3-Angle Adversarial Review**: Khắc phục Multi-DB split-brain, PG overlay view + `source_id` UNIQUE, pre-drop `promote_branch_documents`, tách `(status, approval_status)`, DAG 100% acyclic, đổi `/docs/*` → `/dms/*`, default-deny `portal:only`, path jail/SSRF/HMAC/DOMPurify/HttpOnly/hash-chained `governance_audit_logs`, Requirement Re-anchor, UAT clone & `retest_ready`, `release_waivers`, `release-pack.zip`, `PBWorkbench` bridge (30 ACs). |
| `v1.2` | `2026-12-15` | **Decisions Locked + M8 AI Feedback Learning & Accountability Engine**: Khóa Q1, Q2, Q3, Q5; bổ sung Module `M8: ai-feedback-learning` (3 bảng mới, `LearnedRulesProvider`, `/learning/*`, `/app/learning`, 3 MCP tools, 3 CLI commands, `AC-LEARN-01..05` → 8 modules, 15 gaps, 35 ACs); chỉ giữ lại Q4. |
| `v1.3` | `2026-12-15` | **APPROVED FOR STAGE 2 (Q1–Q5 Locked + 9 Targeted Audit Fixes)**: Khóa nốt **Q4 = Phương án A** (unprofiled `reader` → `client` `portal:only`) và nâng trạng thái Spec lên `APPROVED`. Toàn bộ 9 điểm vá M8 & Governance đã tích hợp: (1) `add_hsg_memory` thêm `salience=0.95` override + `skip_simhash_dedup=True`, lọc `memories.meta` trong `hsg_query()`, Full 3-step HSG Purge (`deleteVectors` + `q.del_mem` + `invalidate_source_query_cache`) trên `revoke`/`needs_revalidation`/`supersede`; (2) lọc `visibility_filter='client_visible'` theo đối tượng đích cho `client_summary`/`/portal/*`, kế thừa `visibility` ở `/from-comment` và hỗ trợ ghi đè `visibility` ở `/review`; (3) chỉ auto-seed `project_governance_policies` khi có auth/env (bảo toàn baseline tests `#L503,597`, `test_agent_hub_bootstrap`), gắn Web UI check vào `auth_method == "session"`, thêm `architecture`/`spec` & `GET/PUT /dms/governance-policy`; (4) thay `<VERIFIED_CORRECTIONS>` bằng `<pb_learned_rules_{nonce}>` & giới hạn `brain.oracle` chỉ ở `explanation`/remediation; (5) bảng `learned_rule_votes` (`UNIQUE(project_id, rule_id, actor_username)`) yêu cầu `>= 2` user độc lập, ẩn `👍`/`/rate` trên `portal:only`; (6) siết 3 POST của `client` (preconditions, `409` bất biến sau ký UAT, rate limit, length caps, check `parent_comment_id`, strip `requirement_id`/`source_memory_ids`); (7) khóa cấp phát `rule_code` trước khi ghi HSG + `target_doc_version`/`target_unit_sha256` auto-staleness; (8) cập nhật GET allowlist `portal:only` (thêm `GET /learning/rules`, approved `/versions` & `/diff`; **gỡ `/kb/exports/*`**); (9) hoàn thiện tham số `/review`/`/revoke`, `is_self_service_auth_route` (`#L843`), `export:download` cho tất cả persona nội bộ, cấm cross-DB SQL JOIN, gỡ `v3_rca_incidents` khỏi `_PROJECT_NO_BRANCH_TABLES`/`_TENANT_COMMON_STATEMENTS`, và hoàn thiện sơ đồ Mermaid (`stateDiagram-v2` + `R_Portal --> DB_Branch`). |
| `v1.4` | `2026-12-17` | **Module `M9: doc-acl-working-sets` (Document-Level ACL, Fast Discovery Triage & Scoped Working Sets)**: Bổ sung `GAP-16`, kiến trúc phễu lọc 3 tầng (`1,000 Base -> 100 User ACL -> 10 Focused Working Set`), Migration `015_doc_acl_and_working_sets.sql` (3 bảng `_PROJECT_ROOT_TABLES` + cột `project_governance_policies.enforce_doc_acl` trên Master DB), bất biến bảo mật `effective_doc_keys = requested ∩ authorized`, hợp đồng REST/MCP/CLI, và tiêu chí chấp nhận `AC-SCOPE-01..05`. |

---

## 10. Module `M9: doc-acl-working-sets` — Document-Level ACL, Fast Discovery Triage & Scoped Working Sets

### 10.1 Kiến trúc Phễu Lọc 3 Tầng (3-Layer Retrieval & Access Funnel)

Trong các dự án doanh nghiệp quy mô lớn (hàng nghìn tài liệu đa nguồn/đa vai trò), việc đưa toàn bộ tài liệu vào truy vấn AI vừa gây loãng ngữ cảnh (context noise) vừa tiềm ẩn rủi ro lộ lọt thông tin giữa các nhóm chức năng. Module **`M9: doc-acl-working-sets`** giải quyết **`GAP-16`** bằng kiến trúc phễu lọc 3 tầng tất định:

```mermaid
flowchart LR
    L1["Layer 1: Project Base Corpus (~1,000 docs)\nAll active/approved docs across sources & branches"]
    L2["Layer 2: User-Authorized ACL Scope (~100 docs)\nEvaluated via document_access_rules (deny-overrides)\n& project_governance_policies.enforce_doc_acl"]
    L3["Layer 3: Focused Working Set (~10 docs)\nFast metadata triage -> document_working_sets\n& document_working_set_items (pinned_version)"]
    OUT["Scoped Retrieval & DMS Execution\neffective_doc_keys = requested ∩ authorized"]

    L1 --> L2 --> L3 --> OUT
```

1. **Tầng 1 — Project Base Corpus (~1,000 docs)**: Toàn bộ phiên bản tài liệu hợp lệ trong `project_id` (`document_versions`), phân loại theo `source_id`, `branch`, `folder_path`, `doc_role`, `tags_json`, `status`, `approval_status`.
2. **Tầng 2 — User-Authorized ACL Scope (~100 docs)**:
   - Điều khiển bởi cờ Master DB **`project_governance_policies.enforce_doc_acl`** (`INTEGER NOT NULL DEFAULT 0` — giữ tương thích ngược tuyệt đối cho các dự án chưa bật ACL; khi đặt `1`, áp dụng **default-deny** và chỉ cho phép truy cập các tài liệu khớp ít nhất một rule `effect='allow'` không hết hạn và không bị phủ bởi bất kỳ rule `effect='deny'` nào).
   - Bảng `document_access_rules` hỗ trợ:
     - `subject_type`: `user` | `persona` | `role` | `all`
     - `target_type`: `doc_key` | `folder_prefix` | `doc_role` | `source_id` | `tag` | `all`
     - `effect`: `allow` | `deny` (**Explicit Deny luôn thắng Allow**)
     - `access_level`: `read` | `comment` | `write` | `approve` | `admin`
     - `expires_at`: hỗ trợ cấp quyền có thời hạn (rule hết hạn `expires_at <= now_ms` bị bỏ qua tự động).
3. **Tầng 3 — Fast Discovery Triage & Focused Working Sets (~10 docs)**:
   - **Fast Discovery Triage**: Quét chỉ mục metadata/tiêu đề/tags/unit-outline trên tập đã được ACL cho phép (~100 docs) trong độ trễ thấp (không đọc toàn văn hay chạy LLM nặng) để chấm điểm `relevance_score` và đề xuất Top-K (~5–15) tài liệu liên quan nhất cho tác vụ hiện tại.
   - **Scoped Working Sets (`document_working_sets` + `document_working_set_items`)**: Cho phép người dùng (hoặc Team Lead qua `is_shared=1`) lưu, kích hoạt (`is_active=1`), ghim phiên bản (`pinned_version`), và giới hạn số lượng (`max_docs_limit`, mặc định `50`) để khoanh vùng chặt ngữ cảnh cho RAG, Hybrid Query, Copilot, và MCP.

### 10.2 Bất biến Bảo mật Cốt lõi (Security Invariant)

$$\text{effective\_doc\_keys} = \text{requested\_doc\_keys} \cap \text{authorized\_doc\_keys}$$

1. **Working Set chỉ được thu hẹp, không bao giờ mở rộng quyền**: Dù một `document_working_sets` (cá nhân hay `is_shared=1`) có chứa `doc_key` đã bị thu hồi quyền hoặc bị phủ rule `deny`, tầng thực thi **luôn tính giao (`∩`) với `authorized_doc_keys` hiện thời** trước khi đọc nội dung, diff, tải file, hoặc truy vấn RAG/HSG.
2. **Explicit Deny Overrides & No Draft Leakage**: Quy tắc `effect='deny'` luôn ghi đè mọi `allow` (kể cả rule theo `role`/`persona`/`all`); riêng tài khoản `client` (`portal:only`) vẫn chịu đồng thời điều kiện `status='active' AND approval_status IN ('approved','auto_approved')`.
3. **Cấm Cross-DB SQL JOIN**: Chính sách `project_governance_policies.enforce_doc_acl` nằm ở Master DB (`_MASTER_ONLY_TABLES`), còn 3 bảng M9 nằm ở `pb_root` (`_PROJECT_ROOT_TABLES`) — luôn đọc qua 2 truy vấn tách biệt và kết hợp trong Python.
4. **Admin Bypass có Kiểm toán**: Tài khoản `role='admin'` (khi không bị giới hạn project scope) giữ quyền quản trị ACL và mọi thao tác grant/revoke ACL đều ghi vào `governance_audit_logs` nối băm.

### 10.3 Migration `015_doc_acl_and_working_sets.sql` & Multi-DB Registration

- **Master DB (`_MASTER_ONLY_TABLES`)**: Bổ sung idempotent cột `enforce_doc_acl INTEGER NOT NULL DEFAULT 0` vào `project_governance_policies` qua `tenant_manager._ensure_doc_v2_columns_on_conn()`.
- **Project Root Tables (`_PROJECT_ROOT_TABLES` & `tenant_manager._V2_PROJECT_ROOT_STATEMENTS`)**: Đăng ký 3 bảng mới (chỉ tạo trong `pb_root`, không tạo trong `pb_br_*` / `pb_src_*`):

```sql
-- 015_doc_acl_and_working_sets.sql (Dual SQLite/PostgreSQL ANSI DDL)
CREATE TABLE IF NOT EXISTS document_access_rules (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    subject_type TEXT NOT NULL,
    subject_value TEXT NOT NULL,
    target_type TEXT NOT NULL,
    target_value TEXT NOT NULL,
    effect TEXT NOT NULL DEFAULT 'allow',
    access_level TEXT NOT NULL DEFAULT 'read',
    granted_by_username TEXT NOT NULL DEFAULT 'system',
    notes TEXT DEFAULT '',
    expires_at BIGINT,
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL,
    UNIQUE(project_id, subject_type, subject_value, target_type, target_value, effect)
);
CREATE INDEX IF NOT EXISTS idx_doc_acl_proj_subj
    ON document_access_rules(project_id, subject_type, subject_value, effect);
CREATE INDEX IF NOT EXISTS idx_doc_acl_proj_target
    ON document_access_rules(project_id, target_type, target_value);

CREATE TABLE IF NOT EXISTS document_working_sets (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    owner_username TEXT NOT NULL,
    name TEXT NOT NULL,
    description TEXT DEFAULT '',
    source_id TEXT,
    branch TEXT NOT NULL DEFAULT 'main',
    is_active INTEGER NOT NULL DEFAULT 0,
    is_shared INTEGER NOT NULL DEFAULT 0,
    max_docs_limit INTEGER NOT NULL DEFAULT 50,
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL,
    UNIQUE(project_id, owner_username, name)
);
CREATE INDEX IF NOT EXISTS idx_working_sets_owner
    ON document_working_sets(project_id, owner_username, is_active);

CREATE TABLE IF NOT EXISTS document_working_set_items (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    working_set_id TEXT NOT NULL,
    doc_key TEXT NOT NULL,
    source_id TEXT NOT NULL DEFAULT '__default__',
    branch TEXT NOT NULL DEFAULT 'main',
    pinned_version TEXT,
    relevance_score DOUBLE PRECISION DEFAULT 0.0,
    added_reason TEXT DEFAULT '',
    added_at BIGINT NOT NULL,
    UNIQUE(working_set_id, source_id, doc_key)
);
CREATE INDEX IF NOT EXISTS idx_ws_items_set
    ON document_working_set_items(project_id, working_set_id);
```

### 10.4 Hợp đồng REST API, MCP Tools & CLI (`M9`)

#### A. REST Endpoints (`/dms/acl/*`, `/dms/discovery/*`, `/dms/working-sets/*`)
| Method & Path | Tham số / Body chính | Quyền tối thiểu & Hành vi |
| :--- | :--- | :--- |
| `GET /dms/acl/rules` | `project_id`, `subject_type?`, `subject_value?`, `target_type?`, `effect?` | `admin` / `pm` / `tech_lead` — liệt kê các rule ACL hiện hành |
| `POST /dms/acl/rules` | `{project_id, subject_type, subject_value, target_type, target_value, effect?, access_level?, notes?, expires_at?}` | `admin` / `pm` — tạo/cập nhật rule ACL (ANSI `ON CONFLICT`) + ghi `governance_audit_logs` |
| `DELETE /dms/acl/rules/{rule_id}` | `project_id` | `admin` / `pm` — thu hồi rule ACL + ghi `governance_audit_logs` |
| `GET /dms/acl/effective` | `project_id`, `source_id?`, `branch?`, `username?` | Mọi user xác thực (chỉ `admin`/`pm` được xem hộ `username` khác) — trả về danh sách `authorized_doc_keys` và lý do áp dụng |
| `POST /dms/discovery/triage` | `{project_id, query, source_id?, branch?, doc_roles?, folder_prefix?, top_k=10}` | Mọi user xác thực — triage metadata tốc độ cao trên tập `authorized_doc_keys`, trả `candidates[]` kèm `relevance_score` & lý do khớp |
| `GET /dms/working-sets` | `project_id`, `include_shared=true` | Mọi user xác thực — liệt kê working sets của bản thân & shared sets |
| `POST /dms/working-sets` | `{project_id, name, description?, source_id?, branch?, is_shared?, max_docs_limit?, items?}` | Mọi user xác thực — tạo working set (ép cắt/từ chối `doc_key` ngoài `authorized_doc_keys` và kiểm tra `max_docs_limit`) |
| `PATCH /dms/working-sets/{set_id}` | `{project_id, name?, description?, is_active?, is_shared?, max_docs_limit?, add_items?, remove_doc_keys?}` | Chủ sở hữu hoặc `admin` — bật `is_active=1` (tự tắt set active cũ cùng owner) hoặc chỉnh sửa danh sách tài liệu |
| `DELETE /dms/working-sets/{set_id}` | `project_id` | Chủ sở hữu hoặc `admin` — xóa working set và toàn bộ items |

#### B. MCP Tools & CLI Parity
- **MCP Tools (`ai/mcp.py`)**:
  - `projectbrain_list_authorized_docs(project_id, source_id?, branch?, doc_role?, folder_prefix?)` — trả về tập tài liệu được phép theo ACL của caller.
  - `projectbrain_manage_doc_acl(project_id, action: list|grant|revoke, ...)` — quản trị ACL (`admin`/`pm`).
  - `projectbrain_triage_docs(project_id, query, top_k=10, source_id?, branch?)` — sàng lọc nhanh tập ~1,000 → ~10 tài liệu trọng tâm trong phạm vi ACL.
  - `projectbrain_manage_working_set(project_id, action: list|create|activate|add_items|remove_items|delete, ...)` — quản lý Working Set; đồng thời mở rộng `projectbrain_hybrid_query` / `projectbrain_query` chấp nhận `working_set_id` hoặc `doc_keys` và luôn áp dụng `effective_doc_keys = requested ∩ authorized`.
- **CLI Commands (`main.py`)**:
  - `doc-acl <project_id> [list|grant|revoke|effective]`
  - `doc-triage <project_id> "<query>" --top-k 10`
  - `working-set <project_id> [list|create|activate|add|remove|delete]`

### 10.5 Tiêu chí Chấp nhận (`AC-SCOPE-01` .. `AC-SCOPE-05`)

- **`AC-SCOPE-01` (Migration 015, Multi-DB Isolation & Backward Compat)**: Migration `015_doc_acl_and_working_sets.sql` tuân thủ 100% ANSI SQLite/PostgreSQL, tạo đủ 3 bảng & 4 chỉ mục trên `pb_root` (`_PROJECT_ROOT_TABLES`, không xuất hiện trong `pb_br_*`/`pb_src_*`), bổ sung idempotent cột `project_governance_policies.enforce_doc_acl` với mặc định `0` để 100% các dự án/bài test hiện hữu tiếp tục vận hành không đứt gãy.
- **`AC-SCOPE-02` (ACL Evaluation & Explicit Deny Precedence)**: Khi `enforce_doc_acl=1`, user chỉ thấy và truy vấn được các tài liệu khớp rule `allow` (theo `user`/`persona`/`role`/`all` và `doc_key`/`folder_prefix`/`doc_role`/`source_id`/`tag`) còn hiệu lực; rule `effect='deny'` luôn ghi đè mọi rule `allow`, và rule hết hạn (`expires_at <= now_ms`) không còn tác dụng.
- **`AC-SCOPE-03` (Security Invariant `requested ∩ authorized`)**: Mọi endpoint DMS (`/content`, `/download`, `/diff`, `/versions`), Retrieval (`/memory/search`, `projectbrain_hybrid_query`), và Working Set đều cưỡng chế bất biến `effective_doc_keys = requested ∩ authorized`; một `shared` Working Set chứa tài liệu bị thu hồi quyền hoặc bị `deny` tuyệt đối không làm rò rỉ nội dung hay vector chunk của tài liệu đó.
- **`AC-SCOPE-04` (Fast Discovery Triage Funnel)**: `POST /dms/discovery/triage` và `projectbrain_triage_docs` sàng lọc metadata trên kho quy mô lớn (1,000+ docs) chỉ trong phạm vi `authorized_doc_keys` và trả về Top-K ứng viên xếp hạng theo `relevance_score` mà không quét/trả về tài liệu ngoài ACL.
- **`AC-SCOPE-05` (Working Set Lifecycle, Limits & Pinning)**: Tạo/kích hoạt/sửa/xóa `document_working_sets` duy trì tối đa 1 set `is_active=1` cho mỗi `(project_id, owner_username)`, thực thi giới hạn `max_docs_limit`, hỗ trợ `pinned_version` trên từng `document_working_set_items`, và cho phép truyền `working_set_id` trực tiếp vào REST/MCP/CLI.
