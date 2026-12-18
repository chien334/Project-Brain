# Kế hoạch Kiến trúc & Đồ thị Tác vụ (Disjoint-File Task DAG): Project-Brain `v3.2.0` — PostgreSQL Scale, Silent Background RAG & Local MoE

> **Plan ID**: `PLAN-PB-LOCAL-MOE-V32`  
> **Target Release**: Project-Brain `v3.2.0`  
> **Status**: `PENDING HUMAN APPROVAL (Strictly Plan Mode — Zero New Source Edits)`  
> **Condition Precedent**: [`SPEC-PB-LOCAL-MOE-V32` (`v1.0 — DRAFT`)](file:///home/andrew/Documents/ollama/Project-Brain/docs/specs/local-moe-scale-and-silent-rag.spec.md)  
> **Workspace Root**: `/home/andrew/Documents/ollama/Project-Brain`  
> **Dedicated Task Checklist**: [`tasks/todo-v32-local-moe.md`](file:///home/andrew/Documents/ollama/Project-Brain/tasks/todo-v32-local-moe.md) *(giữ nguyên `tasks/plan.md` và `tasks/todo.md` của v3.1.0, không ghi đè)*

---

## 1. Tổng quan & Quyết định Kiến trúc Chính (Architecture Decisions)

Kế hoạch triển khai trọn bộ **6 module không chu trình (`M1..M6`)**, xử lý **10 khoảng trống thực chiến (`GAP-V32-01..10`)** và **12 tiêu chí nghiệm thu (`AC-*`)** qua **3 Waves**, **13 tác vụ nguyên tử (`TASK-V32-01` .. `TASK-V32-13`, cỡ `S`/`M`, tối đa `4` tệp/tác vụ)** và **4 cột mốc kiểm chứng (`CP-1` .. `CP-4`)**.

### 1.1 Các Quyết định Kiến trúc Cốt lõi
1. **Chuẩn hóa trên nền 14 tệp hotfix đã thử nghiệm thành công**: Thay vì viết lại, Wave 1 & Wave 2 hoàn thiện triệt để các hotfix đã chứng minh hiệu quả trên DanpheEMR (53.554 AST nodes / 147.292 edges), bổ sung đầy đủ branch batch upsert, tự động `pg_trgm` DDL và test tự động.
2. **Bảo toàn tuyệt đối Bất biến Disjoint File Scope**: Không hai tác vụ nào trong cùng một `parallel_group` chạm trùng một tệp mã nguồn. Điểm hội tụ `runtime_settings.py` + `ollama.py` được cô lập thành tác vụ tuần tự `TASK-V32-05` mở đầu Wave 2 trước khi rẽ nhánh song song Backend SSE (`pm.py`) và Frontend UI (`pm_copilot.js`).
3. **Tách hoàn toàn Blind-Spot & Code-to-Doc thành module độc lập (`blind_spot_analyzer.py`)**: Không nhồi thêm logic vào `doc_synthesizer.py` (đã 130 KB) hay `kb_linker.py` (116 KB), giúp giảm bán kính ảnh hưởng và cho phép chạy song song `TASK-V32-09` (BA), `TASK-V32-10` (KB Blind-Spots), và `TASK-V32-11` (QC) ở Wave 3.
4. **Cơ chế Streaming SSE An toàn Tài nguyên trên CPU/MoE Local**: `POST /pm/search/stream` và `POST /pm/generate-doc/stream` sử dụng `StreamingResponse(media_type="text/event-stream")` với sự kiện có cấu trúc (`meta` → `delta` → `done` / `error`), kiểm tra `await request.is_disconnected()` trong vòng lặp đọc stream để lập tức đóng kết nối `httpx` tới Ollama khi client hủy, tránh kẹt slot suy luận duy nhất (`OLLAMA_NUM_PARALLEL=1`).
5. **Tương thích Dual-Channel Orchestrator (`API_ONLY_100` trên Linux & `HYBRID_60_DESKTOP` trên macOS/Windows)**: Trên máy Linux hiện tại (`client.py preflight` báo `EXECUTION_MODE: API_ONLY_100`), toàn bộ DAG chạy tự động qua `invoke_subagent` theo đội hình **Gemini 4 Neon** (tác vụ `>=4` tệp, kiến trúc, review), **Gemini 4 Hydrogen** (`<=3` tệp, builder song song, test), và **Gemini 4 Carbon** (khóa cứng cho `TASK-V32-13` Security Gate).

---

## 2. System Topology & Interface Contracts

### 2.1 Kiến trúc 2 lớp Tách biệt (CodeGraph AST ∥ Silent Background RAG)

```mermaid
flowchart TB
    subgraph Ingest ["1. Ingestion Layer"]
        CODE["Source Repo (.cs, .ts, .py...)"] --> EXT["extractor_registry.py\n(Relative-path fix + Vendor filter)"]
        DOCS["Fragmented Docs (PDF/MD/DOCX/Config)"] --> SRC["routes/sources.py\n(PB_DOC_SYNC_GRAPHIFY=false)"]
    end

    subgraph Storage ["2. Isolated PostgreSQL Project DB (pb_proj_*)"]
        EXT -->|"execute_values batch\nBEGIN..COMMIT"| AST[("pb_root.nodes (53.5K+)\npb_root.edges (147K+)\npg_trgm GIN indexes")]
        SRC -->|"5x embed dedup\n(bge-m3)"| SRAG[("document_versions\ndocument_units\nmemories + vectors")]
    end

    subgraph Retrieval ["3. Dual Retrieval + Budgeter (runtime_settings.py)"]
        AST -->|"search_nodes() <250ms\n1 symbol/file diversity"| BUDGET["Context Budgeter\n(<=4000 chars RAG +\ndiverse AST symbols)"]
        SRAG -->|"Silent HSG vector search\n(M9 ACL enforced)"| BUDGET
        AST --> BS["blind_spot_analyzer.py\n(Module AST vs doc_units)"]
        SRAG --> BS
    end

    subgraph AI ["4. Local MoE / Cloud Execution Layer"]
        BUDGET --> OLL["OllamaAdapter\nchat() & chat_stream()\n(think=false, max_tokens, TimeoutError)"]
        OLL -->|"SSE: meta/delta/done"| PM["routes/pm.py\n/pm/search/stream"]
        OLL --> BA["ba_rtm.py\nLLM legacy extractor"]
        OLL --> QC["qc_uat.py\nPer-TC symbols + Sanity Validator"]
        BS --> KB["routes/kb.py\n/kb/blind-spots\n/kb/synthesize-module-doc"]
    end

    PM -->|"PB_SILENT_RAG=true\n(Hide raw chunks/scores)"| UI["pm_copilot.js\nProgressive Markdown UI"]
```

### 2.2 Hợp đồng Giao diện & API mới (Interface Signatures)

1. **`PostgresSchemaGraphStore` & `MultiProjectGraphStore` (`graphify_engine/store.py`)**:
   - `search_nodes(self, project_id: str, terms: Sequence[str], branch_name: str = "main", limit: int = 50, source_id: Optional[str] = None) -> List[Dict[str, Any]]`
   - `_pg_bulk_execute(cur, batch_sql, row_sql, rows, template=None, page_size=2000) -> int` (áp dụng cho cả `_sync_to_root_pg`, `_sync_branch_full_pg`, `_sync_branch_partial_pg`).
   - `ensure_root_schema()` tự động chạy `CREATE EXTENSION IF NOT EXISTS pg_trgm` (bọc `try/except psycopg2.Error` an toàn quyền non-superuser) + 2 chỉ mục GIN `idx_pb_root_nodes_label_trgm`, `idx_pb_root_nodes_file_trgm`.

2. **`OllamaAdapter` (`ai/ollama.py`)**:
   - `async def chat_stream(self, messages: List[Dict[str, Any]], model: Optional[str] = None, **kwargs) -> AsyncIterator[str]` — yield từng mảnh text token từ `/api/chat` (`"stream": True`), tôn trọng `PB_OLLAMA_THINK`, `PB_OLLAMA_MAX_TOKENS`, `PB_OLLAMA_TIMEOUT`, ném `TimeoutError` có tên model & thời gian timeout.

3. **Streaming PM Copilot (`server/routes/pm.py`)**:
   - `POST /pm/search/stream` (body: `PMSearchRequest`) → `text/event-stream`:
     - `event: meta` → `{"provider_used", "model_used", "silent_rag", "graph_matches", "pinned_documents", "active_scope"}` *(không gửi raw memory content khi `silent_rag=true`)*
     - `event: delta` → `{"text": "..."}`
     - `event: done` → `{"results": "<full_markdown>", "provider_used", "model_used", "elapsed_ms", "fallback_reason"}`
   - `POST /pm/generate-doc/stream` (body: `PMDocRequest`) → định dạng SSE tương đồng.

4. **BA Legacy LLM Extractor (`graphify_engine/ba_rtm.py`, `server/routes/ba.py`)**:
   - `ExtractFromDocRequest` bổ sung:
     - `extraction_mode: Literal["auto", "deterministic", "llm"] = "auto"` *(hoặc `"deterministic"` tùy quyết định Q1)*
     - `max_units: int = Field(default=25, ge=1, le=100)`
     - `unit_offset: int = Field(default=0, ge=0)`
   - `extract_requirements_from_doc(...)` trả thêm `"extraction_mode_used"`, `"units_processed"`, `"units_total"`.

5. **Cold-Start Blind-Spot Audit & Code-to-Doc Synthesis (`graphify_engine/blind_spot_analyzer.py`, `server/routes/kb.py`)**:
   - `GET /kb/blind-spots?project_id=...&branch=main&min_doc_mentions=2&top_god_nodes=15`
     - Trả về: `{"project_id", "branch", "total_code_nodes", "total_code_edges", "total_doc_versions", "total_doc_units", "coverage_ratio", "documented_modules": [...], "blind_spot_modules": [...], "god_nodes": [...], "stack_risks": [...]}`
   - `POST /kb/synthesize-module-doc`
     - Body: `{"project_id", "branch": "main", "module_name", "doc_key": Optional[str], "save_to_doc_hub": True, "initial_status": "draft", "max_symbols": 40}`
     - Trả về: `{"module_name", "doc_key", "markdown", "symbols_used", "edges_used", "provider_used", "saved_version": Optional[str]}`

6. **QC Per-Testcase Symbol Grounding & Sanity Validator (`graphify_engine/qc_uat.py`, `server/routes/qa_uat.py`)**:
   - `bind_symbols_per_testcase(testcases: List[Dict[str, Any]], candidate_symbols: Sequence[Dict[str, Any]], max_per_case: int = 4) -> List[Dict[str, Any]]`
   - `validate_generated_testcases(testcases: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]` — trả về `(testcases_annotated, sanity_warnings)`.

---

## 3. Đồ thị Tác vụ & Phân bổ Tệp Không Chồng Lấn (Condition-Based Task DAG)

```mermaid
flowchart TD
    subgraph W1 ["Wave 1: PostgreSQL Scale & Silent RAG Core (M1, M2)"]
        subgraph PG1 ["Parallel Group: PG-W1-SCALE (Strictly Disjoint)"]
            T01["TASK-V32-01 (M): PG Batch Sync (Root+Branch), BIGINT/TEXT, pg_trgm GIN, CLI timeout"]
            T02["TASK-V32-02 (S): Graphifyy Relative Path Fix & Vendored Asset Filter"]
            T03["TASK-V32-03 (S): Silent RAG Toggle & 5x Embedding Dedup"]
        end
        T04["TASK-V32-04 (S): Wave 1 Unit & Mock-PG Tests"]
        CP1{{"CP-1: PG Scale + Silent RAG Green + 228 Baseline"}}
    end

    subgraph W2 ["Wave 2: Local MoE Streaming Adapter & Copilot UX (M3)"]
        T05["TASK-V32-05 (S, SEQ): OllamaAdapter chat_stream() + Context Budgeter + Diverse Lookup"]
        subgraph PG2 ["Parallel Group: PG-W2-STREAM (Strictly Disjoint)"]
            T06["TASK-V32-06 (S): SSE Endpoints /pm/search/stream & /pm/generate-doc/stream"]
            T07["TASK-V32-07 (S): Copilot Progressive Markdown Stream & Silent RAG UI"]
        end
        T08["TASK-V32-08 (S): Wave 2 Streaming & Context Budget Tests"]
        CP2{{"CP-2: Streaming SSE + Silent UI + Timeout Diagnostics Green"}}
    end

    subgraph W3 ["Wave 3: Legacy BA Extractor, Blind-Spot Code-to-Doc & QC Hardening (M4, M5, M6)"]
        subgraph PG3 ["Parallel Group: PG-W3-INTELLIGENCE (Strictly Disjoint)"]
            T09["TASK-V32-09 (M): BA LLM-Assisted Legacy Doc Extractor (ba_rtm, routes/ba, ba_workspace)"]
            T10["TASK-V32-10 (M): Blind-Spot Audit & Code-to-Doc Synthesizer (blind_spot_analyzer, routes/kb)"]
            T11["TASK-V32-11 (S): QC Per-Case Symbol Binding & Sanity Validator (qc_uat, routes/qa_uat)"]
        end
        T12["TASK-V32-12 (S): Wave 3 BA/KB/QC Unit & Integration Tests"]
        CP3{{"CP-3: All 6 Modules & 12 ACs Verified"}}
        T13["TASK-V32-13 (S, SEQ, Carbon): Security Audit, OWASP/RBAC/ACL Gate & Full Regression"]
        CP4{{"CP-4: Final v3.2.0 Sign-Off Ready for DanpheEMR Live Re-Benchmark"}}
    end

    T01 --> T04
    T02 --> T04
    T03 --> T04
    T04 --> CP1
    CP1 --> T05
    T05 --> T06
    T05 --> T07
    T06 --> T08
    T07 --> T08
    T08 --> CP2
    CP2 --> T09
    CP2 --> T10
    CP2 --> T11
    T09 --> T12
    T10 --> T12
    T11 --> T12
    T12 --> CP3
    CP3 --> T13
    T13 --> CP4
```

### 3.1 Bảng Phân bổ Disjoint File Scope & Dual-Channel 60/40 Routing

| Task ID | Module | Persona | Channel & Model (`HYBRID_60_DESKTOP`) | `API_ONLY_100` (Linux hiện tại) | Parallel Group | Depends On | Disjoint Target Files (tối đa 4 tệp) | Size |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :---: |
| `TASK-V32-01` | `M1` | `builder` | 🖥️ Ch-A: `gemini-desktop-app` (`--allow-edits`) | ⚡✦ `gemini-4-neon` (`pro`, `high`) | `PG-W1-SCALE` | — | `graphify_engine/store.py`, `core/db.py`, `core/tenant_manager.py`, `main.py` *(4 files)* | `M` |
| `TASK-V32-02` | `M1` | `builder` | ⚡ Ch-B: `gemini-4-hydrogen` (`flash`) | ⚡ `gemini-4-hydrogen` (`flash`, `medium`) | `PG-W1-SCALE` | — | `graphify_engine/extractor_registry.py` *(1 file)* | `S` |
| `TASK-V32-03` | `M2` | `builder` | ⚡ Ch-B: `gemini-4-hydrogen` (`flash`) | ⚡ `gemini-4-hydrogen` (`flash`, `medium`) | `PG-W1-SCALE` | — | `memory/embed.py`, `memory/hsg.py`, `server/routes/sources.py` *(3 files)* | `S` |
| `TASK-V32-04` | `M1,M2` | `test-engineer` | ⚡ Ch-B: `gemini-4-hydrogen` (`flash`) | ⚡ `gemini-4-hydrogen` (`flash`, `medium`) | — | `01, 02, 03` | `tests/test_pg_scale_and_silent_rag.py` *(1 file)* | `S` |
| `TASK-V32-05` | `M2,M3` | `builder` | 🖥️ Ch-A: `gemini-desktop-app` (`--allow-edits`) | ⚡✦ `gemini-4-neon` (`pro`, `high`) | — *(SEQ)* | `04` (`CP-1`) | `ai/ollama.py`, `ai/runtime_settings.py` *(2 files)* | `S` |
| `TASK-V32-06` | `M3` | `builder` | ⚡ Ch-B: `gemini-4-hydrogen` (`flash`) | ⚡ `gemini-4-hydrogen` (`flash`, `high`) | `PG-W2-STREAM` | `05` | `server/routes/pm.py` *(1 file)* | `S` |
| `TASK-V32-07` | `M2,M3` | `builder` | 🖥️ Ch-A: `gemini-desktop-app` (`--allow-edits`) | ⚡ `gemini-4-hydrogen` (`flash`, `high`) | `PG-W2-STREAM` | `05` | `server/static/modules/pm_copilot.js`, `server/static/style.css` *(2 files)* | `S` |
| `TASK-V32-08` | `M3` | `test-engineer` | ⚡ Ch-B: `gemini-4-hydrogen` (`flash`) | ⚡ `gemini-4-hydrogen` (`flash`, `medium`) | — | `06, 07` | `tests/test_local_moe_streaming.py` *(1 file)* | `S` |
| `TASK-V32-09` | `M4` | `builder` | 🖥️ Ch-A: `gemini-desktop-app` (`--allow-edits`) | ⚡✦ `gemini-4-neon` (`pro`, `high`) | `PG-W3-INTELLIGENCE` | `08` (`CP-2`) | `graphify_engine/ba_rtm.py`, `server/routes/ba.py`, `server/static/modules/ba_workspace.js` *(3 files)* | `M` |
| `TASK-V32-10` | `M5` | `builder` | ⚡ Ch-B: `gemini-4-hydrogen` (`flash`) | ⚡ `gemini-4-hydrogen` (`flash`, `high`) | `PG-W3-INTELLIGENCE` | `08` (`CP-2`) | `graphify_engine/blind_spot_analyzer.py` *(new)*, `server/routes/kb.py` *(2 files)* | `M` |
| `TASK-V32-11` | `M6` | `builder` | ⚡ Ch-B: `gemini-4-hydrogen` (`flash`) | ⚡ `gemini-4-hydrogen` (`flash`, `high`) | `PG-W3-INTELLIGENCE` | `08` (`CP-2`) | `graphify_engine/qc_uat.py`, `server/routes/qa_uat.py` *(2 files)* | `S` |
| `TASK-V32-12` | `M4,M5,M6` | `test-engineer` | ⚡ Ch-B: `gemini-4-hydrogen` (`flash`) | ⚡ `gemini-4-hydrogen` (`flash`, `medium`) | — | `09, 10, 11` | `tests/test_ba_llm_extract_and_blind_spots.py`, `tests/test_qc_sanity_validator.py` *(2 files)* | `S` |
| `TASK-V32-13` | `All` | `security-auditor` | ✦ Ch-B: `gemini-4-carbon` (`pro`, `high` — Rule 1) | ✦ `gemini-4-carbon` (`pro`, `high` — Rule 1) | — *(SEQ)* | `12` (`CP-3`) | `docs/security/local-moe-scale-and-silent-rag.security.md` *(read-only code audit)* | `S` |

---

## 4. Chính sách 3-Stage Circuit Breaker (Antigravity Orchestrator)

Mọi tác vụ `builder` và `test-engineer` tuân thủ chính sách tự phục hồi 3 tầng:
- **Stage 1 (`retry_count == 1`)**: `gemini-4-hydrogen` (`Model="flash"`, `reasoning_effort="xhigh"`) — tự sửa nhanh lỗi test/cú pháp trong 1 lượt.
- **Stage 2 (`retry_count == 2`)**: Leo thang lên **`gemini-4-neon`** (`Model="pro"`, `reasoning_effort="high"` / `"xhigh"`) — xử lý lỗi tương tác đa tệp / async stream / SQLite-PG parity.
- **Stage 3 (`retry_count >= 3` hoặc có dấu hiệu bảo mật `auth`/`rbac`/`acl`/`secret`/`xss`)**: Kích hoạt ngắt mạch cứng lên **`gemini-4-carbon`** (`Model="pro"`, `reasoning_effort="high"`).

---

## 5. Rủi ro & Biện pháp Giảm thiểu (Risks & Mitigations)

| Rủi ro | Mức độ | Biện pháp Giảm thiểu |
| :--- | :---: | :--- |
| Thay đổi mặc định `PB_DOC_SYNC_GRAPHIFY=false` làm hỏng unit tests cũ mong đợi `graphify_synced == True` | **High** | Trong code mặc định env là `"true"` (tương thích 100% với 228+ tests); chỉ set `PB_DOC_SYNC_GRAPHIFY=false` và `PB_SILENT_RAG=true` trong `.env` production/local (hoặc per-project policy). |
| Client đóng trình duyệt giữa chừng khi SSE đang stream từ Ollama khiến slot CPU duy nhất bị treo | **High** | Kiểm tra `await request.is_disconnected()` trong generator của `pm.py`, hủy task `httpx.AsyncClient.stream` trong khối `finally` và có test mô phỏng disconnect ở `TASK-V32-08`. |
| LLM-assisted BA extraction quá chậm trên PDF 50+ trang khi chạy CPU | **Medium** | Thêm tham số `max_units=25` + `unit_offset` + gộp 2–3 unit nhỏ vào cùng 1 prompt batch theo `PB_RAG_MAX_CONTEXT_CHARS`, có fallback regex tức thì khi timeout. |
| SQL `pg_trgm` fail trên môi trường PG user không có quyền `CREATE EXTENSION` | **Medium** | Bọc `CREATE EXTENSION IF NOT EXISTS pg_trgm` và `CREATE INDEX ... USING gin` trong `try/except psycopg2.Error` với log cảnh báo duy nhất, không làm crash boot server. |
| Output Markdown stream trong `pm_copilot.js` mở lỗ hổng XSS khi render lũy tiến | **High** | Throttle ~120ms và luôn render qua `PBWorkbench.renderSafeMarkdown(accumulatedText)` (đã qua `DOMPurify`), không nối thẳng HTML thô; kiểm duyệt bắt buộc tại `TASK-V32-13`. |

---

## 6. Verification Checkpoints & Post-Build Live Benchmark

- **`CP-1` (Sau Wave 1)**: `pytest tests/test_pg_scale_and_silent_rag.py tests/test_graphify_store.py tests/test_acceptance_e2e.py` + `228+` baseline xanh.
- **`CP-2` (Sau Wave 2)**: `pytest tests/test_local_moe_streaming.py tests/test_copilot_unified_and_qc_gen.py` xanh + xác minh `POST /pm/search/stream` hủy sạch khi disconnect.
- **`CP-3` (Sau Wave 3)**: `pytest tests/test_ba_llm_extract_and_blind_spots.py tests/test_qc_sanity_validator.py tests/test_ba_rtm.py tests/test_qc_uat.py` xanh (`12/12` AC đạt).
- **`CP-4` (Final Gate + Bật lại Ollama)**: `TASK-V32-13` Security Sign-Off (0 Critical/High) → `systemctl --user start ollama.service` → chạy lại benchmark thực tế trên **DanpheEMR** để đo trước/sau:
  1. TTFT streaming `/pm/search/stream` (`< 50s` vs ~265s chờ im lặng),
  2. Số requirement trích từ `DanpheEMR_UserManual.pdf` (`>= 8` vs `1`),
  3. `GET /kb/blind-spots` (`< 1s`) + `POST /kb/synthesize-module-doc` cho module `Pharmacy`,
  4. `POST /qa/generate-testcases` với symbol riêng cho từng testcase + `sanity_warnings`.
