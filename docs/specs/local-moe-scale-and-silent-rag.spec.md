# Đặc tả Kỹ thuật: Project-Brain `v3.2.0` — Nâng cấp Quy mô PostgreSQL, Silent Background RAG & Tối ưu Local MoE LLM

> **Specification ID**: `SPEC-PB-LOCAL-MOE-V32`  
> **Revision**: `v1.0 — DRAFT FOR HUMAN REVIEW (Stage 1 Output)`  
> **Target Release**: Project-Brain `v3.2.0`  
> **Baseline Audited**: Project-Brain `v3.1.0` (`migrations/001..015`, PostgreSQL 16 + `pgvector` 0.8.5, Local Ollama `qwen3.5:35b-a3b` MoE + `bge-m3`, tested on `fintech-wallet-v3` & `hospital-management-emr` / DanpheEMR: 3.627 code files, 53.554 AST nodes, 147.292 edges)  
> **Status**: `PENDING HUMAN REVIEW (Surface Assumptions & Open Decisions Q1..Q4)`  
> **Author**: Product & Specification Specialist (`spec-engineer`)  
> **Workspace Root**: `/home/andrew/Documents/ollama/Project-Brain`  
> **Artifact Path**: `docs/specs/local-moe-scale-and-silent-rag.spec.md`

---

## 0. Giả định & Quyết định cần xác nhận trước khi Build (Assumptions & Open Decisions)

Các giả định mặc định dưới đây được rút trực tiếp từ quá trình kiểm thử thực tế trên phần cứng 32 GB RAM (Xeon 8C/16T + AMD RX 460 4 GB Vulkan) và repo thực tế DanpheEMR:

1. **Giả định `A1` (Tách lớp Tài liệu & CodeGraph)**: Mặc định bật `PB_DOC_SYNC_GRAPHIFY=false` và `PB_SILENT_RAG=true` cho môi trường production/local; tài liệu phân mảnh chỉ đi vào Document Hub + HSG Vector RAG ngầm, không đẩy node tài liệu vào `pb_root.nodes` của CodeGraph. (Giữ tương thích ngược bằng cờ env để không làm gãy các unit test cũ kiểm tra `graphify_synced == True`.)
2. **Giả định `A2` (Tài khoản & Multi-DB PostgreSQL)**: Giữ nguyên kiến trúc 3-Tier Multi-DB (`projectbrain` Master + `pb_proj_*` Project DBs) và không phá vỡ SQLite fallback dùng cho unit tests (`OM_METADATA_BACKEND=sqlite`).
3. **Giả định `A3` (Local MoE LLM Profile)**: Mặc định tối ưu cho nhóm model MoE cục bộ (`qwen3.5:35b-a3b` với `think=false`, `num_ctx=8192`, tốc độ prefill ~36–40 tok/s và decode ~6–10 tok/s), đồng thời giữ nguyên 100% khả năng chạy trên cloud providers (`gemini`, `openai`, `minimax`).
4. **Giả định `A4` (Hiện trạng working tree)**: 14 tệp đã được hotfix thử nghiệm trong working tree hiện tại (`store.py`, `runtime_settings.py`, `ollama.py`, `extractor_registry.py`, `ba_rtm.py`, `qc_uat.py`, `qa_uat.py`, `sources.py`, `db.py`, `tenant_manager.py`, `embed.py`, `hsg.py`, `main.py`, `pm_copilot.js`) sẽ được **chuẩn hóa, bổ sung unit/integration tests đầy đủ và hoàn thiện phần còn thiếu** trong đợt nâng cấp `v3.2.0`, thay vì đập bỏ làm lại từ đầu.

---

## 1. Phase 0: Capability Map & Build Order (Strictly Acyclic DAG)

Sáng kiến nâng cấp `v3.2.0` giải quyết toàn bộ **10 khoảng trống thực chiến (`GAP-V32-01..10`)** phát hiện qua benchmark `fintech-wallet-v3` và `DanpheEMR`, được phân rã thành **6 module ổn định** với đồ thị phụ thuộc một chiều:

| Module ID | Trách nhiệm chính (Responsibility) | Phụ thuộc vào (Depends on) | Trạng thái nền hiện tại |
| :--- | :--- | :--- | :--- |
| `pg-scale-graph-engine` | Chuẩn hóa DDL PostgreSQL (`BIGINT` timestamp, `TEXT` node/edge IDs, tự động cài `pg_trgm` GIN index); batch atomic `execute_values` cho **cả 3 hàm** PG sync (`_sync_to_root_pg`, `_sync_branch_full_pg`, `_sync_branch_partial_pg`); truy vấn `search_nodes()` toàn đồ thị + lọc đa dạng theo file/tầng kiến trúc; vá `graphifyy>=0.9` relative path + bộ lọc bỏ thư mục vendored (`assets/themes/lib`); tăng timeout sync CLI. | — | Đã prototype ~70% (`_sync_to_root_pg`, `search_nodes`, `extractor_registry`), còn thiếu branch batch upsert, tự động `pg_trgm` DDL, bộ lọc vendored & test PG chuyên sâu. |
| `silent-rag-isolation` | Tách biệt hoàn toàn lớp Silent Background RAG: cờ `PB_DOC_SYNC_GRAPHIFY` & `PB_SILENT_RAG` (lưu được cả qua env lẫn `auth_settings`), khử trùng lặp embedding 5× trên HSG (`embed.py`/`hsg.py`), **RAG Context Budgeter & Deduplicator** (`PB_RAG_MAX_MEM_CHARS`, `PB_RAG_MAX_CONTEXT_CHARS`), cấm rò rỉ thuật ngữ RAG nội bộ trong prompt và ẩn raw chunk/vector score trên Copilot UI (`pm_copilot.js`). | `pg-scale-graph-engine` | Đã prototype ~75%, cần hoàn thiện UI toggle/settings persistence, cấu hình động trong AI Settings UI và test hồi quy đầy đủ. |
| `local-moe-streaming-adapter` | Hoàn thiện `OllamaAdapter` (`chat_stream()` async generator, `PB_OLLAMA_MAX_TOKENS`, `PB_OLLAMA_TIMEOUT`, `PB_OLLAMA_THINK`, `TimeoutError` tường minh); bổ sung **SSE Streaming Endpoints** (`POST /pm/search/stream`, `POST /pm/generate-doc/stream`) + hiển thị từng token theo thời gian thực trên Copilot UI để giảm độ trễ cảm nhận từ ~260s chờ im lặng xuống ~35–45s TTFT; cấu hình ngân sách độ dài súc tích cho câu trả lời tiếng Việt/Anh. | `silent-rag-isolation` | Đã prototype adapter non-stream (~40%); **chưa có** `chat_stream()`, SSE routes và frontend EventSource/ReadableStream consumer. |
| `ba-legacy-doc-extractor` | Nâng cấp `ba_rtm.py` & `POST /ba/requirements/extract-from-doc` hỗ trợ chế độ `extraction_mode: "auto" \| "deterministic" \| "llm"` để trích xuất requirement + Gherkin AC từ tài liệu legacy không theo chuẩn `REQ-xxx` (như `DanpheEMR_UserManual.pdf` 15 trang — trước đây regex chỉ rút được 1/20+ nghiệp vụ), giữ neo chuẩn `(unit_index, unit_sha256)`, lọc trùng và fallback về regex khi offline. | `local-moe-streaming-adapter` | Mới có regex + `REQ-*` heading (~25%); **chưa có** pipeline LLM-assisted chunked extraction. |
| `blind-spot-code-to-doc` | Đóng gói năng lực khám phá codebase khi **chưa chạy source code**: (1) `GET /kb/blind-spots` đối chiếu toàn bộ module AST (`Controllers`/`Services`/Frontend dirs + God Nodes) với `document_units` để xuất bảng Coverage & Điểm mù + cảnh báo rủi ro stack tĩnh (`net461`, EOL Node/CI), (2) `POST /kb/synthesize-module-doc` dùng CodeGraph AST + multi-hop edges + LLM sinh tài liệu đặc tả nháp (`draft`) cho từng module điểm mù và lưu thẳng vào Document Hub. | `pg-scale-graph-engine`, `local-moe-streaming-adapter` | **Mới hoàn toàn (0%)** — mới chạy bằng script thử nghiệm tay trên DanpheEMR. |
| `qc-unified-moe-hardening` | Hoàn thiện động cơ sinh testcase QC cho model MoE local: thống nhất wiring `runtime_settings`, payload diff gọn, gắn `source_symbols` chọn lọc **theo từng testcase** (thay vì lặp nguyên danh sách 12 symbol giống nhau cho mọi testcase), và bổ sung **Post-Generation Sanity Validator** phát hiện lỗi logic/số học thường gặp khi `think=false` (mâu thuẫn boundary/cap, bước test âm tính ngược điều kiện, thiếu assertion). | `local-moe-streaming-adapter`, `ba-legacy-doc-extractor` | Đã prototype ~55% (live LLM wiring + compact diff); **chưa có** per-testcase symbol binding & Sanity Validator. |

### Biểu đồ phụ thuộc & Thứ tự triển khai (3 Waves)

```mermaid
flowchart LR
    subgraph W1 ["Wave 1: Scale Storage & Silent RAG Core"]
        M1["M1: pg-scale-graph-engine"]
        M2["M2: silent-rag-isolation"]
    end

    subgraph W2 ["Wave 2: Local MoE Streaming UX"]
        M3["M3: local-moe-streaming-adapter"]
    end

    subgraph W3 ["Wave 3: Legacy Discovery & PM/BA/QC Intelligence"]
        M4["M4: ba-legacy-doc-extractor"]
        M5["M5: blind-spot-code-to-doc"]
        M6["M6: qc-unified-moe-hardening"]
    end

    M1 --> M2
    M2 --> M3
    M3 --> M4
    M1 --> M5
    M3 --> M5
    M3 --> M6
    M4 --> M6
```

**Thứ tự build chuẩn**: `pg-scale-graph-engine` → `silent-rag-isolation` → `local-moe-streaming-adapter` → (`ba-legacy-doc-extractor` ∥ `blind-spot-code-to-doc`) → `qc-unified-moe-hardening`.

---

## 2. Background, Empirical Gaps & Business Value

### 2.1 Bài toán thực tế (Problem Statement)
Khi đưa Project-Brain `v3.1.0` chạy production trên PostgreSQL 16 + Local MoE (`qwen3.5:35b-a3b`, 32 GB RAM) để phân tích một dự án bệnh viện thực tế hoàn toàn xa lạ (**DanpheEMR**: 3.627 file, 53.554 AST nodes, 147.292 edges, chỉ có 4 file doc + 1 PDF 15 trang), hệ thống bộc lộ **10 vấn đề thực chiến**:

| ID | Nút thắt phát hiện khi test thực tế | Triệu chứng đo được trước tối ưu | Mục tiêu nâng cấp `v3.2.0` |
| :--- | :--- | :--- | :--- |
| `GAP-V32-01` | Đồng bộ PG từng dòng (`autocommit=True`) + cột `VARCHAR(255)` | Timeout sau >10 phút trên 147K edges; lỗi `value too long for varchar(255)`; `embed_logs.ts` tràn `INTEGER`. | Batch `execute_values` atomic `< 45s` cho 53K nodes + 147K edges trên cả root & branch; toàn bộ ID `TEXT` và timestamp `BIGINT`. |
| `GAP-V32-02` | `extractor_registry.py` lệch đường dẫn tương đối với `graphifyy>=0.9` + lẫn thư viện vendor | Quét 3.627 file trả về `0 nodes / 0 edges`; khi sửa xong vẫn cần lọc `wwwroot/assets`, `themes`, `vendor`. | Map path tuyệt đối/tương đối tự động + exclude patterns chuẩn hóa cho vendor/minified assets. |
| `GAP-V32-03` | `lookup_project_graph_matches` chỉ đọc 500–2.500 node đầu + tải toàn bộ 147K edges | Mất **~7.700 ms/query**, bỏ sót >95% codebase (không tìm thấy `BillingController`, `PharmacyController`), 1 file chiếm hết 8 slot. | SQL `search_nodes()` + `pg_trgm` GIN `< 250 ms` trên toàn bộ 53.5K+ nodes, đa dạng 1–2 symbol/file xuyên suốt FE/BE/DAL. |
| `GAP-V32-04` | Tài liệu phân mảnh trộn vào CodeGraph & lộ raw RAG chunk ra UI | Doc headings đẩy code symbols ra khỏi top-K; người dùng bị rối bởi raw memory chunk, sector, vector score. | `PB_DOC_SYNC_GRAPHIFY=false` + `PB_SILENT_RAG=true` mặc định cho chế độ Silent RAG; `0` doc node trong `pb_root.nodes`; UI ẩn raw chunk. |
| `GAP-V32-05` | Embedding HSG lặp 5× cùng một văn bản | Upload 1 PDF 15 trang chậm gấp 5 lần trên CPU `bge-m3`. | Cache/deduplicate embedding cùng văn bản trong `embed.py` / `hsg.py` (tăng tốc ~5×). |
| `GAP-V32-06` | Prompt RAG phình tới 6.607 tokens gây timeout 300s trên MoE local | Prefill mất 166s + decode >160s → chạm timeout 300s và tự rơi về Local RAG (log `failed ()` rỗng). | RAG Context Budgeter (`≤ 2.000` input tokens) + `PB_OLLAMA_MAX_TOKENS` + `TimeoutError` tường minh → 0% fallback sai. |
| `GAP-V32-07` | Chờ im lặng 250–270s không phản hồi trên UI khi chạy local MoE | Trải nghiệm UX tệ trên phần cứng CPU+VRAM nhỏ dù câu trả lời chất lượng tốt. | Streaming SSE (`/pm/search/stream`, `/pm/generate-doc/stream`) + render Markdown lũy tiến, TTFT `< 50s`. |
| `GAP-V32-08` | BA extractor chỉ dùng regex (`deterministic_offline`) | Trên `DanpheEMR_UserManual.pdf` 15 trang chỉ rút được **1 requirement** duy nhất. | Thêm `extraction_mode="llm" \| "auto"` phân tích theo unit PDF/MD, sinh `REQ-*` + Gherkin AC neo theo `unit_sha256`. |
| `GAP-V32-09` | Thiếu công cụ tự động phát hiện "điểm mù tài liệu" & sinh doc nháp từ AST | Phải viết script SQL thủ công mới biết **32/47 module (68%)** chưa có tài liệu (Pharmacy, SSF, Accounting…). | API `GET /kb/blind-spots` + `POST /kb/synthesize-module-doc` sinh tài liệu nháp từ AST khi chưa chạy source code. |
| `GAP-V32-10` | QC testcase lặp cùng 12 symbol cho mọi case & dễ trượt logic/số học khi `think=false` | TC về Patient/Appointment bị gắn symbol `Insurance`; test fintech từng quên clamp trần phí 50.000₫ hoặc đảo điều kiện negative test. | Gắn `source_symbols` chọn lọc theo từng TC + Sanity Validator tự kiểm tra/gắn cờ mâu thuẫn logic trước khi trả về. |

### 2.2 Đối tượng hưởng lợi (Target Personas)
- **PM / Tech Lead**: Nắm ngay kiến trúc, rủi ro hạ tầng và danh sách module thiếu tài liệu trước khi dựng môi trường chạy source code.
- **BA**: Tự động trích xuất danh sách yêu cầu từ tài liệu vận hành/PDF cũ rời rạc và tạo đặc tả nháp cho module chưa có tài liệu.
- **QC**: Sinh testcase bám sát cả tài liệu hướng dẫn lẫn symbol mã nguồn thật, giảm lỗi logic từ model local.
- **DevOps / Platform Engineer**: Vận hành ổn định trên PostgreSQL 16 + `pgvector` và máy chủ nội bộ 32 GB RAM với chi phí API `$0`.

---

## 3. Tech Stack, Commands, Project Structure & Code Style

### 3.1 Tech Stack
- **Runtime**: Python `3.12+` (`.venv` quản lý qua `uv`, tuyệt đối không `pip install` global).
- **Backend**: FastAPI + Uvicorn ASGI, Pydantic v2, `httpx` (async streaming), `psycopg2-binary>=2.9`.
- **Database**: PostgreSQL `16.x` + `pgvector>=0.8` + `pg_trgm` (production Multi-DB), SQLite 3 (offline/test fallback).
- **Local AI**: Ollama (`qwen3.5:35b-a3b` / `qwen3.5-35b-a3b-pb`, `bge-m3`), RapidOCR ONNX + PyMuPDF (`pymupdf`).
- **Frontend**: Vanilla ES Modules SPA (No Node bundler) tại `src/projectbrain/server/static/modules/*.js` + `DOMPurify`.

### 3.2 Executable Commands
```bash
# 1. Cài đặt / đồng bộ môi trường (luôn dùng uv + Python 3.12)
cd /home/andrew/Documents/ollama/Project-Brain
uv sync --python 3.12 --frozen

# 2. Chạy unit test SQLite (nhanh, cô lập khỏi PostgreSQL production)
OM_METADATA_BACKEND=sqlite PB_METADATA_BACKEND=sqlite PB_DB_URL= OM_DB_URL= \
  .venv/bin/pytest tests/test_graphify_store.py tests/test_qc_uat.py tests/test_ba_rtm.py tests/test_copilot_unified_and_qc_gen.py -v

# 3. Chạy bộ test mới cho v3.2.0 (sau khi triển khai)
OM_METADATA_BACKEND=sqlite PB_METADATA_BACKEND=sqlite PB_DB_URL= OM_DB_URL= \
  .venv/bin/pytest tests/test_pg_scale_and_silent_rag.py tests/test_local_moe_streaming.py tests/test_ba_llm_extract_and_blind_spots.py tests/test_qc_sanity_validator.py -v

# 4. Chạy toàn bộ regression suite (228+ tests)
OM_METADATA_BACKEND=sqlite PB_METADATA_BACKEND=sqlite PB_DB_URL= OM_DB_URL= \
  .venv/bin/pytest tests/ -q

# 5. Khởi động / kiểm tra dịch vụ production
systemctl --user restart projectbrain.service
curl -sf http://127.0.0.1:8080/health
```

### 3.3 Project Structure (Target Touchpoints)
```text
src/projectbrain/
├── core/
│   ├── db.py                         # PG DDL adapter (BIGINT timestamps, SQLite compat)
│   └── tenant_manager.py             # Multi-DB provisioning + pg_trgm bootstrap
├── memory/
│   ├── embed.py                      # 5x embedding deduplication cache
│   └── hsg.py                        # Sector-shared vector reuse
├── ai/
│   ├── ollama.py                     # Timeout, think toggle, num_predict, chat_stream()
│   └── runtime_settings.py           # RAG Context Budgeter, search_nodes diversity, stream helpers
├── graphify_engine/
│   ├── extractor_registry.py         # Relative path fix + vendored asset exclusion
│   ├── store.py                      # PG batch execute_values (root + branches), search_nodes, pg_trgm DDL
│   ├── ba_rtm.py                     # LLM-assisted legacy doc extractor + deterministic fallback
│   ├── qc_uat.py                     # Per-testcase symbol matcher + Sanity Validator
│   └── blind_spot_analyzer.py        # [NEW] Static module coverage audit & code-to-doc draft synthesizer
├── server/
│   ├── routes/
│   │   ├── sources.py                # PB_DOC_SYNC_GRAPHIFY toggle & silent RAG ingestion
│   │   ├── pm.py                     # POST /pm/search/stream, POST /pm/generate-doc/stream (SSE)
│   │   ├── ba.py                     # extraction_mode param on /ba/requirements/extract-from-doc
│   │   ├── qa_uat.py                 # Live LLM wiring + sanity_warnings payload
│   │   └── kb.py                     # GET /kb/blind-spots, POST /kb/synthesize-module-doc
│   └── static/modules/
│       └── pm_copilot.js             # Silent RAG hiding + SSE progressive Markdown streaming
└── main.py                           # Configurable PB_GRAPHIFY_SYNC_TIMEOUT & CLI blind-spots command
tests/
├── test_pg_scale_and_silent_rag.py          # [NEW] M1 + M2 tests
├── test_local_moe_streaming.py              # [NEW] M3 tests
├── test_ba_llm_extract_and_blind_spots.py   # [NEW] M4 + M5 tests
└── test_qc_sanity_validator.py              # [NEW] M6 tests
```

### 3.4 Code Style & Conventions
- Type annotations đầy đủ (`from __future__ import annotations`, `typing.Optional`, `Sequence`, `AsyncIterator`).
- Mọi thao tác PostgreSQL phải tương thích cả `psycopg2.extensions.cursor` thật lẫn `RecordingMockCursor` trong unit tests:
```python
def _pg_bulk_execute(
    cur: Any,
    batch_sql: Any,
    row_sql: Any,
    rows: List[Tuple[Any, ...]],
    template: Optional[str] = None,
    page_size: int = 2000,
) -> int:
    if not rows:
        return 0
    if isinstance(cur, psycopg2.extensions.cursor):
        sql_str = batch_sql.as_string(cur) if hasattr(batch_sql, "as_string") else str(batch_sql)
        psycopg2.extras.execute_values(cur, sql_str, rows, template=template, page_size=page_size)
    else:
        for row in rows:
            cur.execute(row_sql, row)
    return len(rows)
```
- Frontend ES modules bắt buộc escape HTML qua `PBWorkbench.escapeHTML` và render Markdown qua `PBWorkbench.renderSafeMarkdown` (không dùng `innerHTML` thô từ output LLM).

---

## 4. Formal Verification Invariants

1. **Invariant `INV-01` (Atomicity & Idempotency of PG Graph Sync)**: Mọi thao tác full-replace hoặc branch-sync trên PostgreSQL với `psycopg2.extensions.cursor` phải chạy trong một transaction duy nhất (`BEGIN` … `COMMIT` / `ROLLBACK`), deduplicate theo khóa chính trước khi gọi `execute_values`, đảm bảo độc giả đồng thời không bao giờ thấy trạng thái đồ thị rỗng hoặc thiếu nửa chừng.
2. **Invariant `INV-02` (Zero CodeGraph Pollution in Silent RAG Mode)**: Khi `PB_DOC_SYNC_GRAPHIFY=false`, bất kỳ tài liệu nào tải lên qua `/sources/upload` đều trả về `graphify_synced: false` và **không** chèn bất kỳ hàng nào vào `pb_root.nodes` hoặc `pb_root.edges`, trong khi `document_versions`, `document_units`, `memories`, `vectors` vẫn đầy đủ và truy vấn được.
3. **Invariant `INV-03` (Silent RAG Non-Leakage)**: Khi `PB_SILENT_RAG=true`: (a) UI Copilot không hiển thị accordion raw `source_memories` / vector score / memory sector; (b) API `/pm/search` vẫn giữ trường `source_memories` cho tương thích ngược nhưng đánh dấu `silent_rag: true`; (c) system/RAG prompt cấm LLM nhắc tên cơ chế nội bộ ("RAG chunk", "vector score", "memory sector").
4. **Invariant `INV-04` (Full-Graph Symbol Recall & Diversity)**: Trên đồ thị có `N > 50.000` nodes, `lookup_project_graph_matches` sử dụng `store.search_nodes()` truy vấn toàn bảng `nodes` (không bị cắt tại 500 hàng đầu, không load bảng `edges`), và giới hạn tối đa 1 symbol/file trong vòng chọn đầu tiên để đảm bảo phủ đa tầng (Frontend + Controller + Service/DAL/Model).
5. **Invariant `INV-05` (Strict Context Budget Bound)**: Khi `PB_RAG_MAX_CONTEXT_CHARS > 0`, tổng độ dài khối ký ức RAG đưa vào prompt LLM không được vượt quá `PB_RAG_MAX_CONTEXT_CHARS + 200` ký tự sau khử trùng lặp, đảm bảo không tràn `num_ctx=8192` của model local.
6. **Invariant `INV-06` (No Secret / Security Downgrade)**: Tất cả endpoint mới (`/pm/search/stream`, `/pm/generate-doc/stream`, `/kb/blind-spots`, `/kb/synthesize-module-doc`) phải kế thừa đầy đủ RBAC (`_authorize_*`, chặn `portal:only` client trên `/kb/*`), áp dụng M9 Document ACL (`effective_doc_keys = requested ∩ authorized`), bọc dữ liệu không tin cậy trong `<pb_doc_nonce_*>` và lọc bí mật qua `sanitize_secret()` (không bao giờ ghi password/connection string vào tài liệu tổng hợp hay SSE event).
7. **Invariant `INV-07` (Graceful Offline / SQLite Fallback)**: Mọi tính năng mới (`pg_trgm`, `chat_stream`, `ba extraction_mode="llm"`, `synthesize-module-doc`, `qc sanity validator`) đều có đường fallback an toàn khi chạy SQLite hoặc không có LLM/Ollama online — **100% baseline tests (228+)** không bị phá vỡ.

---

## 5. User Stories & Acceptance Criteria (Gherkin)

### `M1: pg-scale-graph-engine`
```gherkin
Feature: High-Scale PostgreSQL Graphify Sync & Search
  Scenario: AC-PG-01 Atomic batch sync of 50K+ AST nodes and 140K+ edges
    Given a PostgreSQL project database and a GraphDelta containing 50,000 nodes and 140,000 edges including duplicate keys and IDs longer than 255 characters
    When POST /graphify/sync is called for root or a feature branch
    Then the store deduplicates keys and executes batched execute_values inside an explicit transaction
    And sync completes in under 60 seconds with 0 truncation errors and 0 partial visibility windows

  Scenario: AC-PG-02 Fast full-graph symbol search with multi-file diversity
    Given a PostgreSQL graph with 53,554 AST nodes across 47 backend and 35 frontend modules
    When lookup_project_graph_matches is called with a mixed Vietnamese-English technical query and limit=8
    Then store.search_nodes queries the entire nodes table using pg_trgm indexes without loading edges
    And latency is under 300ms warm
    And the returned 8 symbols span at least 6 distinct source files when available
```

### `M2: silent-rag-isolation`
```gherkin
Feature: Silent Background RAG Isolation & Context Budgeting
  Scenario: AC-SRAG-01 Fragmented document upload stays strictly in silent RAG
    Given PB_DOC_SYNC_GRAPHIFY=false and PB_SILENT_RAG=true
    When a user uploads a 15-page PDF manual with initial_status=approved
    Then POST /sources/upload returns graphify_synced=false
    And pb_root.nodes contains 0 non-code nodes
    And identical chunk texts invoke the embedding provider only once per unique text (5x dedup)

  Scenario: AC-SRAG-02 Context budget prevents local LLM prefill overflow
    Given 10 retrieved RAG memories averaging 2,500 characters each and PB_RAG_MAX_MEM_CHARS=750, PB_RAG_MAX_CONTEXT_CHARS=4000
    When _build_rag_prompt constructs the LLM prompt
    Then duplicate snippets are removed and total memory context stays within 4,200 characters
    And pm_copilot.js hides the raw source_memories accordion when aiSettings.silent_rag is true
```

### `M3: local-moe-streaming-adapter`
```gherkin
Feature: Local MoE SSE Streaming & Diagnostics
  Scenario: AC-MOE-01 Progressive token streaming on /pm/search/stream
    Given Ollama provider is active with qwen3.5-35b-a3b-pb and PB_OLLAMA_THINK=false
    When a client calls POST /pm/search/stream with Accept: text/event-stream
    Then the server emits metadata event (symbols, scope, provider), followed by incremental delta events, and terminates with a done event
    And RBAC and M9 ACL filtering are enforced identically to POST /pm/search

  Scenario: AC-MOE-02 Explicit timeout diagnostics & fallback
    Given Ollama does not respond within PB_OLLAMA_TIMEOUT seconds
    When OllamaAdapter.chat or chat_stream times out
    Then it raises TimeoutError containing the timeout duration and model name (never an empty string)
    And fallback_reason in the response records the sanitized timeout message
```

### `M4: ba-legacy-doc-extractor`
```gherkin
Feature: LLM-Assisted BA Requirement Extraction for Unstructured Legacy Docs
  Scenario: AC-BA-LLM-01 Extract functional requirements from narrative User Manual PDF
    Given an uploaded 15-page narrative PDF manual without explicit REQ-xxx codes
    When POST /ba/requirements/extract-from-doc is called with extraction_mode="llm" (or "auto" with an active LLM)
    Then the engine processes document units in budgeted batches, extracts >= 5 structured requirements with Gherkin AC anchored to (unit_index, unit_sha256)
    And records provider_used="ollama:<model>" (or active LLM) without duplicating existing requirements

  Scenario: AC-BA-LLM-02 Safe deterministic fallback when LLM is unavailable
    Given extraction_mode="auto" and no LLM provider is reachable
    When POST /ba/requirements/extract-from-doc is called
    Then it falls back cleanly to the deterministic EN/VI/JA extractor and returns HTTP 200 with fallback_reason populated
```

### `M5: blind-spot-code-to-doc`
```gherkin
Feature: Cold-Start Blind-Spot Audit & Code-to-Doc Synthesis
  Scenario: AC-KB-BS-01 Detect undocumented code modules without executing source code
    Given a project with synced CodeGraph AST nodes and fragmented documents in document_units
    When GET /kb/blind-spots?project_id=hospital-management-emr is called by an authorized non-client user
    Then it returns documented_modules, blind_spot_modules ranked by AST symbol count, top god_nodes, and coverage_ratio
    And a portal-only client account receives HTTP 403

  Scenario: AC-KB-BS-02 Synthesize draft architecture spec for an undocumented module
    Given an undocumented module "Pharmacy" in CodeGraph AST
    When POST /kb/synthesize-module-doc is called with module_name="Pharmacy" and save_to_doc_hub=true
    Then it collects module AST nodes, top 1-hop edges, and related silent RAG snippets within context budget
    And generates a structured Markdown draft spec citing real file paths
    And saves it as a versioned draft document (doc_key="auto-spec-pharmacy", initial_status="draft") without mutating CodeGraph when PB_DOC_SYNC_GRAPHIFY=false
```

### `M6: qc-unified-moe-hardening`
```gherkin
Feature: QC Testcase Per-Case Symbol Grounding & Logic Sanity Validator
  Scenario: AC-QC-V32-01 Per-testcase symbol binding eliminates boilerplate repetition
    Given 6 generated testcases covering Patient Registration, Appointment, and Insurance Billing
    When POST /qa/generate-testcases completes with include_source_code=true
    Then each testcase attaches only the top relevant source_symbols matched to that testcase's title/steps (not an identical copy of all project symbols)

  Scenario: AC-QC-V32-02 Post-generation sanity validator flags logic/arithmetic slips
    Given an LLM-generated testcase whose negative-test steps contradict its title (e.g., "Invalid password" testcase instructing "enter correct password") or missing expected_result
    When validate_generated_testcases runs before returning the response
    Then the response attaches structured sanity_warnings per testcase without crashing or discarding valid testcases
```

---

## 6. Edge-Case Matrix

| Scenario | Boundary Condition | Expected Behavior |
| :--- | :--- | :--- |
| Duplicate edges inside a single 150K sync payload | Two edges share `(project_id, source, target, relation)` | `_dedup_edges` retains last occurrence before `execute_values`; zero PG `ON CONFLICT cannot affect row a second time` error. |
| PostgreSQL without `pg_trgm` permission | DB user lacks superuser privilege to `CREATE EXTENSION pg_trgm` | Catch `psycopg2.Error`, log warning once, and degrade gracefully to standard sequential `ILIKE` scan without failing startup. |
| Empty or Vietnamese-only query in `search_nodes` | Query has no ASCII technical tokens (e.g., `"kiến trúc tổng thể"`) | `search_nodes` returns `[]` cleanly without SQL syntax error (`ILIKE ANY(ARRAY[])`); RAG semantic vectors handle retrieval. |
| Client disconnects mid-SSE stream | Browser closes tab while Ollama is generating token 200/1800 | FastAPI detects `await request.is_disconnected()`, closes upstream `httpx` stream immediately so Ollama frees its inference slot. |
| Legacy PDF with 100+ pages in BA LLM extractor | `document_units` count = 120 | Batch/cap units per extraction call (`max_units=25` default, paginated/selectable `unit_range`) to avoid multi-hour runs on local CPU. |
| Module name traversal in `synthesize-module-doc` | `module_name="../../etc/passwd"` | Rejected with HTTP 400 by `validate_doc_key` / strict slug regex; queries run strictly against DB AST nodes, never arbitrary filesystem reads. |
| `think=true` model emits empty `content` and puts answer in `thinking` | Ollama response has `message.content == ""` | Both `chat()` and `chat_stream()` handle fallback cleanly and respect `PB_OLLAMA_THINK=false` by default. |

---

## 7. Testing Strategy & Boundaries

### 7.1 Testing Strategy
- **Unit & Mock-PG Tests** (`OM_METADATA_BACKEND=sqlite`): Kiểm chứng mọi module mới với mock `OllamaAdapter`, mock `RecordingMockCursor` và SQLite overlay DB (tốc độ `< 15s`).
- **Live PostgreSQL Integration Tests** (đánh dấu `@pytest.mark.postgres` hoặc chạy khi có `PB_TEST_PG_URL`): Kiểm chứng `execute_values` atomic transaction, `pg_trgm` GIN index, `BIGINT` timestamps và `search_nodes` trên PG 16 thật.
- **Regression Gate**: Toàn bộ `228+` tests hiện hữu phải pass `100%` trước khi đóng bất kỳ Wave nào.

### 7.2 Three-Tier Boundaries
- **Always do**: Chạy focused `pytest` sau mỗi task; kiểm tra `portal:only` RBAC và M9 ACL trên mọi endpoint mới; dùng `.venv/bin/python` (qua `uv`); giữ tương thích SQLite + PostgreSQL song song.
- **Ask first**: Thay đổi schema bảng Master DB mới (migration `016`), bật mặc định `extraction_mode="llm"` gây tăng thời gian chạy trên CPU, hoặc commit/push lên remote git.
- **Never do**: Commit `.env`, `.env.pg`, mật khẩu DB hay connection strings; sửa trực tiếp `tasks/plan.md` / `tasks/todo.md` của v3.1.0; phá vỡ `RecordingMockCursor` tests; để `eval`/raw `innerHTML` trong JS.

---

## 8. Success Criteria (Định lượng)

- [ ] `POST /graphify/sync` (53.5K nodes / 147K edges) trên cả `main` và feature branch hoàn tất `< 60s`, `0` lỗi `varchar(255)` / `integer out of range`.
- [ ] `lookup_project_graph_matches` trên 53.5K nodes đạt `< 300ms` (warm) và trả về symbol trải rộng nhiều tầng (không lặp 1 file).
- [ ] `PB_DOC_SYNC_GRAPHIFY=false` + `PB_SILENT_RAG=true`: `0` doc node trong `pb_root.nodes`, UI ẩn hoàn toàn raw RAG chunks/scores.
- [ ] `POST /pm/search/stream` trả về token đầu tiên (TTFT) `< 50s` trên `qwen3.5-35b-a3b-pb` và hủy slot Ollama ngay khi client ngắt kết nối.
- [ ] `POST /ba/requirements/extract-from-doc` (`extraction_mode="llm"`) trích được `>= 8` requirements có cấu trúc từ `DanpheEMR_UserManual.pdf` (so với `1` trước đây).
- [ ] `GET /kb/blind-spots` tái tạo chính xác bản đồ 15 documented vs. 32 blind-spot modules của DanpheEMR trong `< 1s`, và `POST /kb/synthesize-module-doc` sinh được bản đặc tả nháp hợp lệ cho module `Pharmacy`.
- [ ] `100%` unit tests mới + `228+` baseline tests pass không lỗi hồi quy.

---

## 9. Open Questions (Cần bạn xác nhận trước Stage 3 Build)

1. **`Q1` (Mặc định BA Extraction Mode)**: Bạn muốn `/ba/requirements/extract-from-doc` mặc định là `extraction_mode="auto"` (tự dùng LLM nếu đã cấu hình Ollama/Cloud, fallback regex khi offline) hay mặc định giữ `"deterministic"` và chỉ gọi LLM khi người dùng tick chọn `LLM Extract` trên UI (để tránh chờ ~1–2 phút trên CPU)?
2. **`Q2` (Streaming SSE cho Copilot)**: Bạn muốn bật streaming SSE làm mặc định trên tab Hỏi đáp & Tạo tài liệu của Copilot (`pm_copilot.js`), hay giữ nút bật/tắt (mặc định bật khi provider là `ollama`)?
3. **`Q3` (Commit phần hotfix hiện có)**: 14 tệp hotfix đang nằm ở working tree của `Project-Brain` — bạn muốn gộp chúng thành Wave 1 chuẩn hóa trong `v3.2.0` trên một nhánh riêng (ví dụ `feat/v32-local-moe-silent-rag`) hay giữ thẳng trên `main`?
4. **`Q4` (Code-to-Doc Synthesis Drafts)**: Khi `POST /kb/synthesize-module-doc` tạo đặc tả nháp cho module điểm mù (như `Pharmacy`), bạn muốn mặc định lưu ở trạng thái `draft` (chờ BA/Lead duyệt mới đẩy vào Silent RAG) hay cho phép tùy chọn `auto_approve` khi test nội bộ?
