# Danh sách Tác vụ Chi tiết (Task Checklist): Project-Brain `v3.2.0` — PostgreSQL Scale, Silent RAG & Local MoE

> **Spec**: [`docs/specs/local-moe-scale-and-silent-rag.spec.md`](file:///home/andrew/Documents/ollama/Project-Brain/docs/specs/local-moe-scale-and-silent-rag.spec.md)  
> **Plan**: [`docs/plans/local-moe-scale-and-silent-rag.plan.md`](file:///home/andrew/Documents/ollama/Project-Brain/docs/plans/local-moe-scale-and-silent-rag.plan.md)  
> **Baseline Test Command**: `OM_METADATA_BACKEND=sqlite PB_METADATA_BACKEND=sqlite PB_DB_URL= OM_DB_URL= .venv/bin/pytest`

---

## Wave 1: PostgreSQL Scale & Silent RAG Core (`M1`, `M2`)

### Task 1 (`TASK-V32-01`): Hoàn thiện PostgreSQL Batch Sync (Root + Branches), DDL `BIGINT`/`TEXT` & `pg_trgm` GIN

**Description:** Chuẩn hóa toàn bộ tầng lưu trữ PostgreSQL cho repo lớn (50K+ AST nodes): mở rộng `_pg_bulk_execute` (`psycopg2.extras.execute_values` trong transaction `BEGIN..COMMIT`) sang cả `_sync_branch_full_pg` và `_sync_branch_partial_pg`; đảm bảo `ensure_root_schema()` tự khởi tạo `pg_trgm` + GIN index trên `nodes(label, source_file)` với fallback an toàn khi thiếu quyền superuser; kiểm tra đầy đủ chuyển đổi `BIGINT` timestamp trong `db.py`/`tenant_manager.py` và timeout cấu hình được `PB_GRAPHIFY_SYNC_TIMEOUT` trong `main.py`.

**Acceptance criteria:**
- [ ] `_sync_to_root_pg`, `_sync_branch_full_pg`, và `_sync_branch_partial_pg` đều dùng batch `execute_values` trên real PG cursor và giữ nguyên hành vi fallback trên `RecordingMockCursor`.
- [ ] `ensure_root_schema()` tạo `pg_trgm` GIN index trên `label` và `source_file` (không crash nếu DB không có quyền extension).
- [ ] `search_nodes()` hoạt động trên cả root lẫn branch overlay, trả `[]` sạch khi danh sách `terms` rỗng.

**Verification:**
- [ ] Tests pass: `OM_METADATA_BACKEND=sqlite PB_METADATA_BACKEND=sqlite PB_DB_URL= OM_DB_URL= .venv/bin/pytest tests/test_graphify_store.py tests/test_acceptance_e2e.py -k "postgres or graphify_store or schema" -v`
- [ ] Live PG check: `EXPLAIN ANALYZE` trên `pb_proj_hospital_management_emr_6b931c32` dùng index GIN `< 100ms`.

**Dependencies:** None (`parallel_group: PG-W1-SCALE`)

**Files likely touched:**
- `src/projectbrain/graphify_engine/store.py`
- `src/projectbrain/core/db.py`
- `src/projectbrain/core/tenant_manager.py`
- `src/projectbrain/main.py`

**Estimated scope:** Medium (4 files)

---

### Task 2 (`TASK-V32-02`): Chuẩn hóa `graphifyy>=0.9` Relative Path Mapping & Bộ lọc Vendored Assets

**Description:** Hoàn thiện `extractor_registry.py` để map chính xác cả đường dẫn tương đối (`commonpath`) lẫn tuyệt đối từ `graphifyy>=0.9`, đồng thời bổ sung danh sách thư mục/mẫu vendored mặc định cần loại trừ (`wwwroot/assets`, `wwwroot/themes`, `bower_components`, `*.min.js`, `*.bundle.js`, có thể ghi đè qua `PB_GRAPHIFY_EXTRA_EXCLUDES`) để không bao giờ hút thư viện bên thứ 3 vào AST Graph.

**Acceptance criteria:**
- [ ] Trích xuất AST từ workspace có đường dẫn tương đối trả đúng 100% nodes/edges (không rơi về 0).
- [ ] Các file minified/vendored trong `assets/`, `themes/`, `vendor/` bị lọc tự động trước khi đưa vào `extract()`.

**Verification:**
- [ ] Tests pass: `OM_METADATA_BACKEND=sqlite PB_METADATA_BACKEND=sqlite PB_DB_URL= OM_DB_URL= .venv/bin/pytest tests/test_graphify_integration.py tests/test_etl_and_flow_plugins.py -v`

**Dependencies:** None (`parallel_group: PG-W1-SCALE`)

**Files likely touched:**
- `src/projectbrain/graphify_engine/extractor_registry.py`

**Estimated scope:** Small (1 file)

---

### Task 3 (`TASK-V32-03`): Hoàn thiện Silent Background RAG Toggle & 5× Embedding Deduplication

**Description:** Chuẩn hóa cờ `PB_DOC_SYNC_GRAPHIFY` trong `routes/sources.py` (hỗ trợ cả form param `sync_graphify` override theo request nếu cần, mặc định tôn trọng env) và hoàn thiện khử trùng lặp vector `bge-m3` trong `memory/embed.py` & `memory/hsg.py` để 5 sector HSG chia sẻ cùng 1 lệnh gọi embedding cho nội dung trùng nhau.

**Acceptance criteria:**
- [ ] Khi `PB_DOC_SYNC_GRAPHIFY=false`, upload MD/PDF/DOCX lưu đầy đủ `document_versions`, `document_units`, `memories`, `vectors` và trả `graphify_synced: false` với `0` node chèn vào CodeGraph.
- [ ] Upload 1 tài liệu kích hoạt tối đa 1 lệnh gọi embed trên mỗi văn bản chunk duy nhất (giảm ~5× số request tới Ollama `/api/embeddings`).

**Verification:**
- [ ] Tests pass: `OM_METADATA_BACKEND=sqlite PB_METADATA_BACKEND=sqlite PB_DB_URL= OM_DB_URL= .venv/bin/pytest tests/test_dms_routes.py tests/test_audit_remediation.py -v`

**Dependencies:** None (`parallel_group: PG-W1-SCALE`)

**Files likely touched:**
- `src/projectbrain/memory/embed.py`
- `src/projectbrain/memory/hsg.py`
- `src/projectbrain/server/routes/sources.py`

**Estimated scope:** Small (3 files)

---

### Task 4 (`TASK-V32-04`): Viết Bộ Unit & Mock-PG Test cho Wave 1 (`M1`, `M2`)

**Description:** Tạo `tests/test_pg_scale_and_silent_rag.py` kiểm chứng đầy đủ các bất biến `INV-01`, `INV-02`, `INV-04`: deduplication trước batch upsert, mock-PG fallback, `search_nodes` đa dạng theo file, vendor exclusion, `PB_DOC_SYNC_GRAPHIFY=false`, và 5× embedding dedup.

**Acceptance criteria:**
- [ ] Bao phủ đầy đủ `AC-PG-01`, `AC-PG-02`, `AC-SRAG-01` và các edge case (empty terms, duplicate edges, non-superuser `pg_trgm` error).
- [ ] Toàn bộ test chạy `< 5s` trong chế độ SQLite cô lập.

**Verification:**
- [ ] Tests pass: `OM_METADATA_BACKEND=sqlite PB_METADATA_BACKEND=sqlite PB_DB_URL= OM_DB_URL= .venv/bin/pytest tests/test_pg_scale_and_silent_rag.py -v`

**Dependencies:** `TASK-V32-01`, `TASK-V32-02`, `TASK-V32-03`

**Files likely touched:**
- `tests/test_pg_scale_and_silent_rag.py`

**Estimated scope:** Small (1 file)

---

### Checkpoint `CP-1`: Sau Wave 1 (`TASK-V32-01` .. `TASK-V32-04`)
- [ ] `tests/test_pg_scale_and_silent_rag.py` và `tests/test_graphify_store.py` pass 100%.
- [ ] Toàn bộ `228+` baseline tests pass không hồi quy.

---

## Wave 2: Local MoE Streaming Adapter & Copilot UX (`M3`)

### Task 5 (`TASK-V32-05`): Nâng cấp `OllamaAdapter.chat_stream()` & Chuẩn hóa RAG Context Budgeter

**Description:** Bổ sung `async def chat_stream()` trong `ai/ollama.py` (đọc NDJSON streaming từ Ollama `/api/chat` với `"stream": True`, tôn trọng `PB_OLLAMA_THINK`, `PB_OLLAMA_MAX_TOKENS`, `PB_OLLAMA_TIMEOUT`, hỗ trợ `TimeoutError` tường minh); bổ sung `run_rag_chat_stream()` và `run_pm_doc_generation_stream()` trong `ai/runtime_settings.py` tái sử dụng `_compact_rag_memory_lines()` và `_select_diverse()`, kèm trường `silent_rag` & cấu hình ngân sách trả lời súc tích.

**Acceptance criteria:**
- [ ] `OllamaAdapter.chat_stream()` yield từng token incremental và xử lý fallback `thinking` nếu `content` rỗng.
- [ ] `run_rag_chat_stream()` phát `meta` → các `delta` → `done`, và tự động fallback sang Local RAG (kèm `fallback_reason` rõ ràng) nếu provider lỗi hoặc timeout.
- [ ] `_compact_rag_memory_lines()` đảm bảo tổng ký tự RAG không vượt `PB_RAG_MAX_CONTEXT_CHARS + 200` (`INV-05`).

**Verification:**
- [ ] Tests pass: `OM_METADATA_BACKEND=sqlite PB_METADATA_BACKEND=sqlite PB_DB_URL= OM_DB_URL= .venv/bin/pytest tests/test_copilot_unified_and_qc_gen.py -v`

**Dependencies:** `CP-1` (`TASK-V32-04`) — **Sequential**

**Files likely touched:**
- `src/projectbrain/ai/ollama.py`
- `src/projectbrain/ai/runtime_settings.py`

**Estimated scope:** Small (2 files)

---

### Task 6 (`TASK-V32-06`): Triển khai SSE Endpoints `/pm/search/stream` & `/pm/generate-doc/stream`

**Description:** Thêm hai endpoint streaming `POST /pm/search/stream` và `POST /pm/generate-doc/stream` vào `server/routes/pm.py` dùng chung toàn bộ logic RBAC, M9 Document ACL (`_resolve_pm_doc_scope`), pinned docs, silent RAG & learned rules với bản non-stream; theo dõi `await request.is_disconnected()` để đóng stream Ollama ngay khi client ngắt kết nối.

**Acceptance criteria:**
- [ ] `POST /pm/search/stream` và `POST /pm/generate-doc/stream` trả `Content-Type: text/event-stream` với chuẩn `event: meta`, `event: delta`, `event: done`.
- [ ] Áp dụng đúng 100% phân quyền RBAC + M9 ACL (`effective_doc_keys = requested ∩ authorized`) và `sanitize_secret()` cho mọi lỗi.
- [ ] Ngắt kết nối client giải phóng generator & đóng `httpx` stream ngay lập tức.

**Verification:**
- [ ] Tests pass: `OM_METADATA_BACKEND=sqlite PB_METADATA_BACKEND=sqlite PB_DB_URL= OM_DB_URL= .venv/bin/pytest tests/test_copilot_unified_and_qc_gen.py -v`

**Dependencies:** `TASK-V32-05` (`parallel_group: PG-W2-STREAM`)

**Files likely touched:**
- `src/projectbrain/server/routes/pm.py`

**Estimated scope:** Small (1 file)

---

### Task 7 (`TASK-V32-07`): Nâng cấp Copilot UI Streaming Lũy tiến & Ẩn Raw RAG (`pm_copilot.js`)

**Description:** Cập nhật `server/static/modules/pm_copilot.js` và `style.css` để tiêu thụ `POST /pm/search/stream` & `POST /pm/generate-doc/stream` bằng `fetch` + `ReadableStream` + `AbortController` (có nút "Dừng tạo" cho người dùng), render Markdown lũy tiến qua `PBWorkbench.renderSafeMarkdown` (throttled ~120ms, an toàn XSS), và giữ chế độ Silent RAG ẩn hoàn toàn raw memory chunks/scores khi `state.aiSettings.silent_rag === true`.

**Acceptance criteria:**
- [ ] Câu trả lời hiển thị dần từng đoạn trên tab Hỏi đáp & Tạo tài liệu thay vì spinner im lặng; có nút Hủy (Abort) hoạt động tức thì.
- [ ] Tự động fallback về `POST /pm/search` thường nếu endpoint stream trả về `404`/`405`.
- [ ] Zero raw `innerHTML` chưa qua `DOMPurify` / `escapeHTML`.

**Verification:**
- [ ] Syntax check JS: `node --check src/projectbrain/server/static/modules/pm_copilot.js` (nếu có Node) hoặc kiểm tra bằng Python/Playwright test hiện có.

**Dependencies:** `TASK-V32-05` (`parallel_group: PG-W2-STREAM`)

**Files likely touched:**
- `src/projectbrain/server/static/modules/pm_copilot.js`
- `src/projectbrain/server/static/style.css`

**Estimated scope:** Small (2 files)

---

### Task 8 (`TASK-V32-08`): Viết Bộ Test Streaming SSE, Disconnect & Context Budget (`M3`)

**Description:** Tạo `tests/test_local_moe_streaming.py` kiểm chứng `OllamaAdapter.chat_stream()`, timeout diagnostics (`TimeoutError`), `/pm/search/stream` SSE event sequence, M9 ACL enforcement trên stream, client disconnect cancellation, và `PB_RAG_MAX_CONTEXT_CHARS` bound.

**Acceptance criteria:**
- [ ] Bao phủ `AC-SRAG-02`, `AC-MOE-01`, `AC-MOE-02` với mock `httpx.MockTransport`.
- [ ] Xác minh `fallback_reason` không bao giờ là chuỗi rỗng khi timeout.

**Verification:**
- [ ] Tests pass: `OM_METADATA_BACKEND=sqlite PB_METADATA_BACKEND=sqlite PB_DB_URL= OM_DB_URL= .venv/bin/pytest tests/test_local_moe_streaming.py -v`

**Dependencies:** `TASK-V32-06`, `TASK-V32-07`

**Files likely touched:**
- `tests/test_local_moe_streaming.py`

**Estimated scope:** Small (1 file)

---

### Checkpoint `CP-2`: Sau Wave 2 (`TASK-V32-05` .. `TASK-V32-08`)
- [ ] `tests/test_local_moe_streaming.py` + `tests/test_copilot_unified_and_qc_gen.py` pass 100%.
- [ ] Streaming SSE + Silent RAG UI verified không lỗi JS/XSS.

---

## Wave 3: Legacy BA Extractor, Blind-Spot Code-to-Doc & QC Hardening (`M4`, `M5`, `M6`)

### Task 9 (`TASK-V32-09`): Nâng cấp BA LLM-Assisted Requirement Extractor cho Tài liệu Legacy (`M4`)

**Description:** Mở rộng `ba_rtm.py`, `routes/ba.py`, và `ba_workspace.js` để hỗ trợ `extraction_mode: "auto" | "deterministic" | "llm"` cùng `max_units`/`unit_offset`. Ở chế độ LLM, gom `document_units` theo batch trong ngân sách `PB_RAG_MAX_CONTEXT_CHARS`, yêu cầu LLM trả JSON danh sách yêu cầu (`title`, `description`, `gherkin_ac`, `priority`, `req_type`, `unit_index`), neo chặt theo `(unit_index, unit_sha256)`, chống trùng lặp, và fallback về deterministic regex khi offline.

**Acceptance criteria:**
- [ ] Tài liệu tường thuật không chứa `REQ-xxx` (như User Manual PDF) trích xuất được danh sách requirements có cấu trúc + Gherkin AC khi chạy `extraction_mode="llm"`.
- [ ] Fallback sạch về `deterministic_offline` khi không có LLM online (HTTP 200 + `fallback_reason`).
- [ ] UI `ba_workspace.js` có chọn chế độ `Auto / Nhanh (Regex) / Chuyên sâu (LLM)`.

**Verification:**
- [ ] Tests pass: `OM_METADATA_BACKEND=sqlite PB_METADATA_BACKEND=sqlite PB_DB_URL= OM_DB_URL= .venv/bin/pytest tests/test_ba_rtm.py -v`

**Dependencies:** `CP-2` (`TASK-V32-08`) (`parallel_group: PG-W3-INTELLIGENCE`)

**Files likely touched:**
- `src/projectbrain/graphify_engine/ba_rtm.py`
- `src/projectbrain/server/routes/ba.py`
- `src/projectbrain/server/static/modules/ba_workspace.js`

**Estimated scope:** Medium (3 files)

---

### Task 10 (`TASK-V32-10`): Xây dựng Module `blind_spot_analyzer.py` & KB Blind-Spot / Code-to-Doc API (`M5`)

**Description:** Tạo `graphify_engine/blind_spot_analyzer.py` và gắn 2 endpoint mới vào `routes/kb.py`: (1) `GET /kb/blind-spots` tính toán trực tiếp trên GraphStore + `document_units` (hỗ trợ cả PostgreSQL lẫn SQLite) trả danh sách module đã có doc vs. điểm mù xếp theo số AST symbols, top God Nodes theo bậc đồ thị, và tỷ lệ bao phủ; (2) `POST /kb/synthesize-module-doc` thu thập AST nodes + 1-hop edges của một module chỉ định, gọi LLM sinh bản đặc tả kiến trúc/luồng nghiệp vụ Markdown và tùy chọn lưu thành tài liệu `draft` trong Document Hub (tôn trọng `PB_DOC_SYNC_GRAPHIFY=false`).

**Acceptance criteria:**
- [ ] `GET /kb/blind-spots` chạy `< 1s` trên 53.5K nodes, chặn `portal:only` client (HTTP 403).
- [ ] `POST /kb/synthesize-module-doc` kiểm tra chặt `module_name` (chặn path traversal HTTP 400), bọc dữ liệu trong `<pb_doc_nonce_*>`, và lưu bản `draft` vào Document Hub không làm bẩn CodeGraph.

**Verification:**
- [ ] Tests pass: `OM_METADATA_BACKEND=sqlite PB_METADATA_BACKEND=sqlite PB_DB_URL= OM_DB_URL= .venv/bin/pytest tests/test_live_project_kb.py -v`

**Dependencies:** `CP-2` (`TASK-V32-08`) (`parallel_group: PG-W3-INTELLIGENCE`)

**Files likely touched:**
- `src/projectbrain/graphify_engine/blind_spot_analyzer.py` *(new)*
- `src/projectbrain/server/routes/kb.py`

**Estimated scope:** Medium (2 files)

---

### Task 11 (`TASK-V32-11`): Hoàn thiện QC Per-Testcase Symbol Grounding & Sanity Validator (`M6`)

**Description:** Cải tiến `graphify_engine/qc_uat.py` và `routes/qa_uat.py` để: (1) sau khi LLM sinh danh sách testcase, hàm `bind_symbols_per_testcase()` chấm điểm khớp token giữa từng testcase (`title + steps + expected`) với tập AST symbol ứng viên và chỉ gắn tối đa 4 symbol sát nhất cho từng testcase (xóa bỏ tình trạng lặp y hệt 12 symbol cho mọi case); (2) bổ sung `validate_generated_testcases()` phát hiện tự động các lỗi hay gặp của MoE `think=false` (mâu thuẫn tiêu đề âm tính vs bước test dương tính, thiếu expected assertion, trùng lặp bước/tiêu đề) và trả `sanity_warnings` trong response.

**Acceptance criteria:**
- [ ] Mỗi testcase trong `/qa/generate-testcases` chỉ gắn symbol thực sự liên quan tới nghiệp vụ của testcase đó (`<= 4` symbols).
- [ ] `validate_generated_testcases()` gắn cờ chính xác các ca mâu thuẫn negative-test và thiếu assertion mà không làm crash hay xóa testcase hợp lệ.

**Verification:**
- [ ] Tests pass: `OM_METADATA_BACKEND=sqlite PB_METADATA_BACKEND=sqlite PB_DB_URL= OM_DB_URL= .venv/bin/pytest tests/test_qc_uat.py tests/test_copilot_unified_and_qc_gen.py -v`

**Dependencies:** `CP-2` (`TASK-V32-08`) (`parallel_group: PG-W3-INTELLIGENCE`)

**Files likely touched:**
- `src/projectbrain/graphify_engine/qc_uat.py`
- `src/projectbrain/server/routes/qa_uat.py`

**Estimated scope:** Small (2 files)

---

### Task 12 (`TASK-V32-12`): Viết Bộ Test cho Wave 3 (`M4`, `M5`, `M6`)

**Description:** Tạo `tests/test_ba_llm_extract_and_blind_spots.py` và `tests/test_qc_sanity_validator.py` kiểm chứng toàn bộ `AC-BA-LLM-01..02`, `AC-KB-BS-01..02`, `AC-QC-V32-01..02`, bao gồm kiểm thử RBAC `portal:only` 403 và path-traversal 400.

**Acceptance criteria:**
- [ ] Toàn bộ 6 AC của Wave 3 có test tự động độc lập chạy trên SQLite mock LLM.

**Verification:**
- [ ] Tests pass: `OM_METADATA_BACKEND=sqlite PB_METADATA_BACKEND=sqlite PB_DB_URL= OM_DB_URL= .venv/bin/pytest tests/test_ba_llm_extract_and_blind_spots.py tests/test_qc_sanity_validator.py -v`

**Dependencies:** `TASK-V32-09`, `TASK-V32-10`, `TASK-V32-11`

**Files likely touched:**
- `tests/test_ba_llm_extract_and_blind_spots.py`
- `tests/test_qc_sanity_validator.py`

**Estimated scope:** Small (2 files)

---

### Checkpoint `CP-3`: Sau Wave 3 (`TASK-V32-09` .. `TASK-V32-12`)
- [ ] Tất cả 4 file test mới của `v3.2.0` pass 100%.
- [ ] Toàn bộ 12 Acceptance Criteria đã được chứng minh bằng test.

---

### Task 13 (`TASK-V32-13`): Security Audit (Gemini 4 Carbon) & Full Regression Sign-Off

**Description:** Kiểm toán bảo mật OWASP toàn diện cho toàn bộ thay đổi `v3.2.0`: kiểm tra RBAC/M9 ACL trên SSE routes và `/kb/blind-spots`/`/kb/synthesize-module-doc`, kiểm tra SQL injection trên `search_nodes` (`psycopg2.sql`), XSS trên SSE Markdown rendering (`pm_copilot.js`), rò rỉ secret/password trên logs và generated docs, và chạy toàn bộ `228+` baseline + v3.2 test suite.

**Acceptance criteria:**
- [ ] Báo cáo kiểm toán `docs/security/local-moe-scale-and-silent-rag.security.md` đạt **0 Critical / 0 High**.
- [ ] Toàn bộ test suite (`tests/`) pass 100%.

**Verification:**
- [ ] Tests pass: `OM_METADATA_BACKEND=sqlite PB_METADATA_BACKEND=sqlite PB_DB_URL= OM_DB_URL= .venv/bin/pytest tests/ -q`

**Dependencies:** `CP-3` (`TASK-V32-12`) — **Sequential (Rule 1 Security Gate)**

**Files likely touched:**
- `docs/security/local-moe-scale-and-silent-rag.security.md` *(report only)*

**Estimated scope:** Small (1 report file)

---

### Checkpoint `CP-4`: Final `v3.2.0` Release Gate & Live DanpheEMR Re-Benchmark
- [ ] Security Audit Sign-Off (`0 Critical / 0 High`).
- [ ] Khởi động lại `ollama.service` + `projectbrain.service` và tái kiểm chứng 4 chỉ số thực tế trên DanpheEMR (TTFT streaming `< 50s`, BA PDF extraction `>= 8 reqs`, `/kb/blind-spots` `< 1s`, QC per-case symbols).
