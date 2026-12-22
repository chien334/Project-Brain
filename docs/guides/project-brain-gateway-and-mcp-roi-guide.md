# Hướng Dẫn Sử Dụng & So Sánh ROI: Project-Brain LLM Gateway Smart Context + MCP KB Pipeline

**Phạm vi:** Tối ưu hóa chi phí token, độ trễ và độ chính xác khi chạy Local LLM (ODC air-gapped) qua **Ubuntu Gateway `:8090`** và **Mac Mini M5 Pro 48GB** (`qwen4-coding` / `ges-coder-fast`).  
**Đối tượng:** Admin / PM, Developer (CodeVista), BA / QC.  
**Bảo mật:** Tài liệu **KHÔNG** chứa secret, API key hoặc mật khẩu thật. Mọi giá trị `<YOUR_PB_PAT>`, `<YOUR_GATEWAY_KEY>`, `<SERVER_IP>`, `<project_id>` đều là placeholder cần thay bằng thông tin cấp phát nội bộ của dự án.

> **Nguồn số liệu:** 100% chỉ số định lượng trong tài liệu và biểu đồ được lấy nguyên bản từ hai báo cáo đo thực tế ngày `2026-12-22 UTC` trên dự án `hospital-suite`:
> - Luồng 1 (Gateway A/B): [`docs/reports/gateway_ab_benchmark_report.json`](../reports/gateway_ab_benchmark_report.json) (`ges-macmini-ab-20261222T045958Z`)
> - Luồng 2 (MCP vs Direct Raw): [`docs/reports/mcp_vs_direct_benchmark_report.json`](../reports/mcp_vs_direct_benchmark_report.json) (`m01-mcp-vs-direct-20261222T053730Z`)

---

## 1. Tổng Quan Kiến Trúc 2 Luồng Tối Ưu Hóa cho ODC Local LLM

Khi đội ngũ ODC dùng Local LLM trong mạng air-gapped, hai nút thắt lớn nhất là: (1) **nhiễu hội thoại agent lặp lại** (log CI tràn ANSI, file đọc trùng nhiều lần, block `<think>` cũ) làm phình KV-cache và kéo dài thời gian prefill; và (2) **đẩy nguyên file mã nguồn / tài liệu thô** vượt trần ngữ cảnh của máy local, vừa chậm vừa sót file.

Project-Brain giải quyết triệt để hai vấn đề này bằng **2 luồng độc lập và bổ trợ lẫn nhau**:

### 1.1. Sơ đồ A — Luồng 1: LLM Gateway `/v1` (Smart Context Filter + KV Cache)

Luồng 1 chạy **thuần CPU, 0 lệnh gọi LLM phụ** ngay bên trong Gateway (`src/projectbrain/gateway/context_distiller.py`), sau bước chặn bí mật DLP và trước bộ nén cứu hộ `60,000` tokens (`context_compactor.py`).

```mermaid
flowchart LR
  subgraph DIRECT["Nhánh đi thẳng (profile = off)"]
    direction LR
    CV0["CodeVista IDE (27,430 tok)"] --> RAW0["Gửi nguyên log ANSI + file trùng + think cũ"] --> MAC0["Mac Mini M5 Pro (37.3s Cold)"]
  end

  subgraph OPT1["Luồng 1: Project-Brain Gateway /v1 (Balanced / Weak Local)"]
    direction LR
    CV1["CodeVista IDE"] --> DLP["DLP Secret Preflight"]
    DLP --> S0["Stage 0: Xóa ANSI / CR / log lặp / think cũ"]
    S0 --> S1["Stage 1: Gộp tool/read_file trùng (giữ HEAD)"]
    S1 --> S2["Stage 2: Cắt phần cũ ít liên quan (giữ tail)"]
    S2 --> S3["Stage 3 (tùy chọn): Auto-Enrich KB (ACL + DLP)"]
    S3 --> COMP["Nén cứu hộ 60k (nếu vượt trần)"]
    COMP --> MAC1["Mac Mini M5 Pro (10,093-12,725 tok | 16.1s-19.6s Cold)"]
    MAC1 --> KV["KV Cache Turn 2: 99.6%-99.7% Hit (~820-841 ms)"]
  end
```

### 1.2. Sơ đồ B — Luồng 2: Project-Brain MCP `/mcp-http` (CodeGraph + 11-Group Docs KB)

Luồng 2 tối ưu ngay tại **tầng truy xuất ngữ cảnh**: thay vì để AI agent đọc toàn bộ file raw (dễ chạm trần `140,000` ký tự), agent gọi các công cụ MCP để chỉ lấy **đúng phần tài liệu / nút đồ thị / caller liên quan**.

```mermaid
flowchart LR
  subgraph DIRECT2["Nhánh đọc file thô (Direct Raw)"]
    direction LR
    CV2["CodeVista / Agent"] --> FS["Đọc nguyên 2-5 file thô (46k-471k chars)"]
    FS --> CAP["Trần an toàn 140,000 chars (cắt/bỏ sót file)"]
    CAP --> LLM2["Mac Mini Local LLM (12,897-38,414 tok | 50.0s-88.6s)"]
  end

  subgraph OPT2["Luồng 2: Project-Brain MCP KB Pipeline (/mcp-http)"]
    direction LR
    CV3["CodeVista / Agent"] --> MCP["Project-Brain MCP (30 tools live)"]
    MCP --> DOC["11-Group Docs KB (discover + get_document_content)"]
    MCP --> GRAPH["CodeGraph + Graphify (callers / impact)"]
    DOC --> PACK["Ngữ cảnh tinh gọn (932-4,734 tok)"]
    GRAPH --> PACK
    PACK --> LLM3["Mac Mini Local LLM (10.8s-35.0s E2E | 100.0% accuracy)"]
  end
```

> **Cách hai luồng kết hợp:** Dùng **Luồng 2 (MCP `/mcp-http`)** để ngay từ đầu chỉ đưa `~1k–4.7k` tokens chất lượng cao vào phiên làm việc; dùng **Luồng 1 (Gateway `/v1` `balanced` hoặc `weak_local`)** để tiếp tục lọc log terminal, gộp các lần `read_file` trùng và giữ ổn định tiền tố KV-cache suốt các lượt trao đổi dài.

---

## 2. Biểu Đồ Trực Quan & Số Liệu Đo Thực Tế (`Mac Mini M5 Pro` + `hospital-suite`)

![Project-Brain Gateway & MCP ROI Comparison](../reports/charts/gateway_and_mcp_roi_comparison.png)

*Cấu hình đo thực tế: Ubuntu Gateway `http://192.168.80.70:8090`, upstream `macmini-m5` (`qwen4-coding` / `ges-coder-fast`, Mac Mini M5 Pro 48GB), dự án `hospital-suite`, `temperature=0`, `stream=false`.*

### 2.1. Kết Quả Luồng 1 — LLM Gateway Smart Context (A/B Benchmark)

Kịch bản đo: phiên coding agent xác định gồm **17 tin nhắn (~27,430 upstream tokens thực tế)** chứa 2 lần đọc file không liên quan, 3 lần đọc `services/booking_service.py` (v1, v2 bị thay thế bởi v3 HEAD), 2 output terminal đầy ANSI/CR/dòng lặp, và 1 block `<think>` cũ. Mỗi chế độ có thẻ hệ thống riêng (`Bench-A3`, `Bench-B3`, `Bench-C3`) để Turn 1 luôn bắt đầu ở `0.0%` KV cache.

#### Bảng chi tiết từng lượt (Turn 1 Cold & Turn 2 Warm)

| Chế độ (`profile`) | Lượt | Distilled | Ước lượng (`Before → After`) | Est. Saved % | Dedup Tools | Upstream `prompt_tokens` | Giảm so với `off` | `cached_tokens` (`Cache Hit %`) | `comp` / `total` tok | Latency (`ms` / `s`) | Speedup vs `off` | Độ chính xác |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **Mode A (`off`)** | Turn 1 (Cold) | `false` | `27,943 → 27,943` | `0.0%` | `0` | `27,430` | Baseline | `0` (`0.0%`) | `128` / `27,558` | `37,303.0 ms` (`37.3s`) | `1.00x` | **PASS** (`3`, `250`, L103) |
| **Mode A (`off`)** | Turn 2 (Warm) | `false` | `28,110 → 28,110` | `0.0%` | `0` | `27,601` | Baseline | `27,557` (**`99.8%`**) | `13` / `27,614` | `847.2 ms` (`0.8s`) | `1.00x` | **PASS** (1-line fix) |
| **Mode B (`balanced`, ~24k)** | Turn 1 (Cold) | `true` | `27,943 → 14,143` | **`49.4%`** | `2` | **`12,725`** | **`-53.6%`** (`-14,705`) | `0` (`0.0%`) | `128` / `12,853` | `19,586.4 ms` (`19.6s`) | **`1.90x`** | **PASS** (`3`, `250`, L103) |
| **Mode B (`balanced`, ~24k)** | Turn 2 (Warm) | `true` | `28,109 → 14,309` | **`49.1%`** | `2` | **`12,896`** | **`-53.3%`** (`-14,705`) | `12,852` (**`99.7%`**) | `13` / `12,909` | `840.5 ms` (`0.8s`) | `1.01x` | **PASS** (1-line fix) |
| **Mode C (`weak_local`, ~12k)** | Turn 1 (Cold) | `true` | `27,943 → 11,311` | **`59.5%`** | `2` | **`10,093`** | **`-63.2%`** (`-17,337`) | `0` (`0.0%`) | `128` / `10,221` | `16,103.6 ms` (`16.1s`) | **`2.32x`** | **PASS** (`3`, `250`, L103) |
| **Mode C (`weak_local`, ~12k)** | Turn 2 (Warm) | `true` | `28,114 → 11,482` | **`59.2%`** | `2` | **`10,263`** | **`-62.8%`** (`-17,338`) | `10,220` (**`99.6%`**) | `13` / `10,276` | `819.6 ms` (`0.8s`) | `1.03x` | **PASS** (1-line fix) |

#### Tổng hợp 2 lượt & Mật độ KV-Cache VRAM

| Chỉ số | Mode A (`off`) | Mode B (`balanced`) | Mode C (`weak_local`) |
| :--- | :---: | :---: | :---: |
| **Tổng upstream `prompt_tokens` (2 lượt)** | `55,031` | **`25,621`** (`-53.4%`) | **`20,356`** (`-63.0%`) |
| **Tổng thời gian E2E (2 lượt)** | `38,150.2 ms` (`38.2s`) | **`20,426.9 ms`** (`20.4s`, **`1.87x`**) | **`16,923.2 ms`** (`16.9s`, **`2.25x`**) |
| **Peak KV-Cache context slot (Turn 2)** | `27,601` tokens (`1.00x`) | **`12,896`** tokens (**`2.14x`** mật độ) | **`10,263`** tokens (**`2.69x`** mật độ) |
| **KV Cache Hit % (Turn 2)** | `99.8%` | **`99.7%`** | **`99.6%`** |
| **Độ chính xác** | `2/2 PASS` | **`2/2 PASS`** | **`2/2 PASS`** |

*Ghi nhận telemetry 7 ngày ngay sau lượt đo (`post_benchmark_smart_context_stats`): `total_requests = 120`, `distilled_requests = 12`, `tokens_before_total = 336,089`, `tokens_after_total = 153,497`, `tokens_saved_total = 182,592` (`avg_saved_pct = 54.3%`), `deduped_tools_total = 24`, `enriched_requests = 0`, `prompt_tokens_total = 925,763`, `cached_tokens_total = 151,553` (`avg_cache_hit_pct = 16.4%`).*

---

### 2.2. Kết Quả Luồng 2 — Project-Brain MCP KB Pipeline vs Đọc File Thô (`hospital-suite`)

Để đo **tách biệt thuần tác động của MCP**, lượt benchmark này đặt `smart_context_profile = "off"`, `max_tokens = 220`, `reasoning_effort = "none"`, `direct_raw_char_cap = 140,000` chars. Trên `:8090` có sẵn **30 công cụ MCP**. Sau bài đo đã kiểm chứng DB sạch (`auth_api_keys_remaining = 0`, `gateway_keys_remaining = 0`).

| Kịch bản | Hạng mục | Direct Raw `prompt_tokens` | MCP `prompt_tokens` | Tiết kiệm Token (%) | Nguồn gốc → Raw / MCP ctx (chars) | Direct Latency (`s`) | MCP Tool + LLM = E2E (`s`) | Speedup E2E (LLM-only) | Độ chính xác Direct vs MCP |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **S1** | Kiến trúc & HMAC (`ContextForwarder` + Zero-Direct-DB) | `12,897` | **`4,734`** | **`8,163`** (**`-63.3%`**) | `46,384` → `46,856` raw / `14,810` MCP | `63.2s` (`63,156.9 ms`) | `0.7s` + `10.1s` = **`10.8s`** (`10,840.8 ms`) | **`5.83x`** (`6.23x`) | `6/6 (100.0%)` vs **`6/6 (100.0%)`** |
| **S2** | Spec nghiệp vụ Spa (`DefaultSlotDurationMinutes`, `<`, `api/SpaAppointment`) | `20,835` | **`2,372`** | **`18,463`** (**`-88.6%`**) | `630,669` → `90,086` raw* / `7,164` MCP | `50.0s` (`49,992.0 ms`) | `2.7s` + `19.1s` = **`21.9s`** (`21,850.7 ms`) | **`2.29x`** (`2.62x`) | `6/6 (100.0%)` vs **`6/6 (100.0%)`** |
| **S3** | Truy vết Impact `maskSpaPiiText()` trên 10 file TypeScript | `38,414` | **`932`** | **`37,482`** (**`-97.6%`**) | `471,210` → `140,084` raw* / `2,197` MCP | `88.6s` (`88,603.5 ms`) | `6.1s` + `28.9s` = **`35.0s`** (`35,018.1 ms`) | **`2.53x`** (`3.07x`) | `1/6 (16.7%)` vs **`6/6 (100.0%)*`** |
| **Tổng (S1–S3)** | **Cộng dồn / Weighted** | **`72,146`** | **`8,038`** | **`64,108`** (**`-88.9%`**) *(TB: `-83.2%`)* | — | **`201.8s`** (`201,752.4 ms`) | `9.6s` + `58.1s` = **`67.7s`** (`67,709.6 ms`) | **`2.98x`** (`3.47x`) *(TB: `3.55x`)* | **`13/18 (72.2%)`** vs **`18/18 (100.0%)`** |

#### Ghi chú minh bạch về cắt cụt (truncation) & độ chính xác ở S2 / S3

- **S2 (Direct Raw bị cắt một file lớn):** Trong 3 file nguồn (`total_source_chars = 630,669`), file `SpaAppointmentService.cs` (`606,548` chars) bị cắt xuống `65,618` chars (`truncated_any = true`). Do phần đầu spec và đầu file vẫn còn đủ thông tin nên Direct đạt `6/6`; MCP gọi `projectbrain_discover_documents` + `projectbrain_get_document_content` chỉ trích `7,164` chars (`2,372` tokens) và cũng đạt `6/6`.
- **S3 (Direct Raw bỏ sót 8/10 file; kiểm toán thủ công):** Toàn bộ 10 file TypeScript có `total_source_chars = 471,210` (~479KB trên ổ đĩa), vượt ngưỡng ngữ cảnh an toàn của Local LLM nên Direct Raw bị chặn ở trần `140,084` chars (`truncated_any = true`): chỉ nạp được `2/10` file (`agentManager.ts` đầy đủ + `salesConsultantAgent.ts` cắt còn `26,621/38,777` chars) và **bỏ sót hoàn toàn 8 file** (`spaFastPathHandler.ts`, `spaLeakageGuard.ts`, `spaSpecialistOrchestrator.ts`, `centralWorkflowOrchestrator.ts`, `domainWorkerRegistry.ts`, `cashierBillingWorker.ts`, `executiveBiWorker.ts`, `multiBranchFranchiseWorker.ts`). Vì model nhắc tên `spaLeakageGuard.ts` chỉ để báo là **không có trong context**, điểm Direct Raw đã được **điều chỉnh thủ công từ `2/6` (regex tự động) xuống `1/6 (16.7%)`**.
- **S3 (MCP đủ 10/10 file & 24 callers, dừng ở trần output `max_tokens=220`):** Hai lệnh MCP (`projectbrain_query_codegraph` `313.6 ms` + `projectbrain_query_graphify(action="callers", branch="main")` `5,829.4 ms`) trả đủ **10/10 file** và **toàn bộ 24 hàm gọi kèm số dòng** ở cả 4 nhóm `(a)–(d)` trong `2,197` chars (`932` tokens). Câu trả lời của model đạt `6/6` về file coverage và đã liệt kê xong nhóm `(a)` trước khi chạm trần `finish_reason: "length"` (`max_tokens = 220`).

#### Phát hiện kỹ thuật thực tế trên `:8090` (`known_platform_finding`)

1. `projectbrain_query_graphify(action="query")` hiện gặp lỗi `'Object of type datetime is not JSON serializable'` trên PostgreSQL — trong khi đó hãy ưu tiên `action="callers"` hoặc kết hợp `projectbrain_query_codegraph` + `projectbrain_discover_documents`.
2. `projectbrain_query` mặc định truy vấn nhánh engagement `'develop-ges'` (có thể trả `0` kết quả khi `relation_depth=0` với các nguồn được index trên nhánh `'main'`), còn `projectbrain_discover_documents` mặc định sạch ở nhánh `'main'` (`relevance 0.8889` trên `src_core_module_guide`). Khi gọi tool tài liệu hoặc graphify, nên **truyền rõ `branch: "main"`** nếu nguồn được index trên `main`.

---

## 3. Hướng Dẫn Sử Dụng & Cấu Hình Chi Tiết Cho Từng Vai Trò

### 3.1. Admin / PM — Bật Smart Context & Quản Trị Hạn Mức

1. **Bật bộ lọc ngữ cảnh thông minh tại `/app/admin/gateway` → tab `Settings` (khu vực *"Lọc Context Thông Minh"*):**
   - **Chế độ lọc Context (`smart_context_profile`):**
     - `off` — *Tắt (chỉ nén cứu hộ 60k)*.
     - `balanced` — *Cân bằng (`~24,000` tokens)*: **khuyến nghị mặc định** cho Mac Mini M5 Pro 48GB dùng chung.
     - `weak_local` — *Máy Local yếu / Low-VRAM (`~12,000` tokens)*: lọc mạnh để ép ngữ cảnh gọn, ưu tiên tốc độ & VRAM.
     - `custom` — *Tùy chỉnh ngưỡng tokens (`4,000` .. `60,000`)*.
   - **Tự động bơm ngữ cảnh Project-Brain KB (`Auto-Enrich`):** Mặc định **tắt**. Khi bật, hệ thống chỉ chèn `250–2,500` tokens từ KB (tuân thủ ACL, che bí mật DLP, timeout `250ms` fail-open, tự chặn tài khoản `client`/`auditor`).
   - Bấm **Lưu cấu hình Lọc Context**. Nếu ô hiển thị nhãn `Khóa bởi .env`, giá trị đó đang bị ghi đè cứng từ file `.env.ges` của máy chủ.
2. **Theo dõi ROI & kiểm soát chi phí tại `/app/admin/audit?tab=usage` (*Thống kê Token & Lưu lượng*):**
   - Chọn cửa sổ thời gian **`1 ngày (Hôm nay)` / `7 ngày qua` / `30 ngày qua`**.
   - Lọc theo **Dự án** hoặc tìm theo **Username / tên hiển thị / vai trò**.
   - Theo dõi 5 thẻ tổng hợp (*Trước → Sau*, *Token Tiết Kiệm*, *Prompt Cache Hit*, *Lượt lọc & Dedup*, *Dự án & Người dùng*), bảng **Tổng hợp theo Dự án** và bảng **Chi tiết theo Từng Người & Hạn mức Cap** để điều chỉnh `Daily Cap` hợp lý cho từng thành viên.

### 3.2. Developer (CodeVista) — Kết Nối Gateway + MCP Thay Vì Nhồi File Raw

1. **Lấy cấu hình tự động tại `/app/onboarding`:** Chọn đúng dự án & client CodeVista để tải bộ cấu hình mẫu, hoặc tham chiếu mẫu JSON chuẩn dưới đây (thay mọi `<...>` bằng giá trị thật của bạn):

```json
{
  "gateway": {
    "url": "http://<SERVER_IP>:8090/v1",
    "brokerUrl": "http://<SERVER_IP>:8090",
    "requireAuth": true,
    "lockProviders": true,
    "allowDeviceFlow": true,
    "modelRefreshSeconds": 60
  },
  "network": {
    "allowedHosts": ["<SERVER_IP>"]
  },
  "mcp": {
    "servers": {
      "project-brain": {
        "type": "remote",
        "url": "http://<SERVER_IP>:8090/mcp-http",
        "headers": {
          "Authorization": "Bearer <YOUR_PB_PAT>",
          "X-PB-Project-Id": "<project_id>"
        },
        "oauth": false,
        "protocol": "auto"
      }
    }
  }
}
```

Kiểm tra nhanh kết nối từ terminal máy trạm:

```bash
codevista login --gateway-url http://<SERVER_IP>:8090
codevista mcp list
```

2. **Thói quen gọi MCP tools để tiết kiệm 63%–98% tokens:**

| Nhu cầu công việc | Công cụ MCP nên dùng | Thay thế cho cách cũ tốn token |
| :--- | :--- | :--- |
| Tìm tài liệu kiến trúc / spec nghiệp vụ | `projectbrain_discover_documents` → `projectbrain_get_document_content` (truyền `branch: "main"` nếu repo index ở `main`) | Đọc cả 3–5 file `.md` + code `.cs/.ts` hàng trăm KB |
| Truy vết ai đang gọi hàm / phạm vi ảnh hưởng (blast radius) | `projectbrain_query_graphify(action="callers" \| "impact", branch="main")` *(tránh `action="query"` do lỗi serialization `datetime` hiện tại)* | Mở thủ công 10 file TS/CS để grep & nhồi vào prompt |
| Tìm class, function, file, node trong đồ thị mã nguồn | `projectbrain_query_codegraph` *(ghi chú: trên `:8090` live hiện không có tool `projectbrain_search_code`; công cụ truy vấn mã nguồn chính thức trong 30 tools live là `projectbrain_query_codegraph`)* | Dán nguyên thư mục mã nguồn vào khung chat |

> **Mẹo nhắc prompt ngắn gọn cho CodeVista:** *"Dùng `projectbrain_discover_documents` hoặc `projectbrain_query_codegraph` + `projectbrain_query_graphify(action='callers', branch='main')` của Project-Brain MCP trước; chỉ đọc file cục bộ khi cần sửa đúng dòng code mục tiêu."*

### 3.3. BA / QC — Dùng 11 Nhóm Tài Liệu Chuẩn Tại `/app/docs`

Tại `/app/docs`, hệ thống hỗ trợ phân loại tự động và khởi tạo **11 nhóm tài liệu SDLC/ODC chuẩn** (khớp `DEFAULT_TAXONOMY` trong `doc_server_picker.js`):

| Mã nhóm (`doc_group`) | Thư mục chuẩn | Nhãn tiếng Việt / English | Các loại tài liệu (`doc_role`) tiêu biểu |
| :--- | :--- | :--- | :--- |
| `01-requirements` | `/01-requirements` | Yêu cầu nghiệp vụ / Requirements | `brd`, `prd`, `srs`, `user_story`, `change_request` |
| `02-design` | `/02-design` | Thiết kế / Design | `ui_ux_design`, `screen_spec`, `system_design`, `db_design` |
| `03-architecture` | `/03-architecture` | Kiến trúc / Architecture | `architecture`, `adr`, `api_contract`, `tech_spec` |
| `04-development` | `/04-development` | Phát triển / Development | `coding_guideline`, `setup_guide`, `module_doc` |
| `05-testing-qa` | `/05-testing-qa` | Kiểm thử & QA / Testing & QA | `test_plan`, `test_case`, `checklist`, `uat_report` |
| `06-user-guide` | `/06-user-guide` | Hướng dẫn sử dụng / User Guide | `user_guide`, `admin_guide`, `onboarding_guide`, `faq` |
| `07-operations` | `/07-operations` | Vận hành / Operations | `runbook`, `deployment_guide`, `release_notes` |
| `08-security-compliance` | `/08-security-compliance` | Bảo mật & Tuân thủ / Security & Compliance | `security_policy`, `audit_report` |
| `09-project-management` | `/09-project-management` | Quản lý dự án / Project Management | `project_plan`, `meeting_notes`, `handover` |
| `10-client-qa` | `/10-client-qa` | Hỏi đáp khách hàng / Client Q&A | `qa_log`, `clarification`, `client_decision` |
| `11-general` | `/11-general` | Tài liệu chung / General | `general` |

**Quy trình tối ưu cho BA / QC:**
- Khi tải lên hoặc đồng bộ tài liệu mới ở `/app/docs`, phân loại đúng vào 11 nhóm (hệ thống tự so sánh SHA-256 để bỏ qua file không đổi).
- Khi hỏi Copilot hoặc tra cứu spec / quyết định khách hàng (`10-client-qa`) / kịch bản kiểm thử (`05-testing-qa`), **chọn bộ lọc theo `doc_group` / `doc_groups`** thay vì truy vấn toàn bộ kho tài liệu — giúp giảm mạnh nhiễu chéo và giữ prompt token ở mức tối thiểu (tương tự kịch bản **S2** giảm từ `20,835` xuống `2,372` tokens, `-88.6%`).

---

## 4. Ma Trận Chọn Cấu Hình Theo Phần Cứng ODC

| Môi trường phần cứng ODC | Cấu hình `smart_context_profile` | Mục tiêu token | MCP `/mcp-http` | Ghi chú vận hành |
| :--- | :---: | :---: | :---: | :--- |
| **Máy yếu / Low-VRAM (`8GB–16GB` hoặc `16–24GB` VRAM)** | **`weak_local`** | `~12,000` | **Bắt buộc bật** | Trong benchmark `27.4k → 10.1k` (`-63.2%`), cold prefill `2.32x` (`16.1s`), mật độ KV `2.69x`, cache Turn 2 `99.6%` (`819.6 ms`). Ngăn tràn VRAM trên phiên agent dài. |
| **Mac Mini M5 Pro `48GB` (Gateway `:8090` dùng chung)** | **`balanced`** | `~24,000` | **Khuyến nghị bật mặc định** | Trong benchmark `27.4k → 12.7k` (`-53.6%`), cold prefill `1.90x` (`19.6s`), mật độ KV `2.14x`, cache Turn 2 `99.7%` (`840.5 ms`), không cắt nhầm file đang thao tác dưới 24k. |
| **Team đông người cùng chia sẻ 1 máy GPU/Mac Mini** | **`balanced`** hoặc **`weak_local`** *(khi cao điểm)* | `12,000–24,000` | **Bắt buộc cho truy vấn repo lớn** | Kết hợp đặt `Daily Cap` theo user tại `/app/admin/audit?tab=usage` và bắt buộc agent tra cứu CodeGraph/Docs qua MCP để tối đa hóa số phiên KV-cache song song. |
| **Debug đối chiếu chất lượng thô / Benchmark baseline** | **`off`** *(hoặc `custom` `4,000–60,000`)* | Chỉ nén cứu hộ `60,000` | Tùy nhu cầu đo | Chỉ dùng tạm khi kiểm chứng A/B hoặc cần đối chiếu output gốc; nhớ khôi phục về `balanced` / `weak_local` sau khi xong. |

---

## 5. Cách Đọc Chỉ Số Trên Dashboard & Kiểm Chứng Lại

### 5.1. Ý nghĩa các cột tại `/app/admin/audit?tab=usage`

| Cột / Thẻ trên UI | Ý nghĩa |
| :--- | :--- |
| **`Trước → Sau` (`Before → After`)** | Tổng số token ước lượng đầu vào trước và sau khi bộ **Lọc Context Thông Minh** xử lý. |
| **`Tiết kiệm (Saved / %)`** | Số token cắt giảm được (`Before - After`) và tỷ lệ phần trăm tiết kiệm tương ứng. |
| **`Cache (Cached / %)`** | Số `prompt_tokens` tái sử dụng được từ KV/Prompt Cache của upstream (lấy từ `usage.prompt_tokens_details.cached_tokens`) và tỷ lệ `%` cache hit. Lưu ý: con số 7 ngày gộp cả request cũ chưa có cột `cached_tokens` nên thấp hơn tỷ lệ `99.6%–99.8%` của phiên multi-turn ấm. |
| **`Dedup`** | Tổng số kết quả tool / `read_file` trùng lặp đã được gộp gọn (chỉ giữ phiên bản HEAD mới nhất). |
| **`Hạn mức ngày (Cap)`** | Hạn mức token/ngày được cấp cho từng người dùng (`Unlimited` nếu không giới hạn, `LLM off` nếu tắt quyền gọi AI). |

### 5.2. Các HTTP Response Headers `X-PB-Context-*`

Mỗi phản hồi từ `/v1/chat/completions` trên Gateway trả kèm các header chẩn đoán không chứa dữ liệu nhạy cảm:

| Header | Nguồn phát | Ý nghĩa |
| :--- | :--- | :--- |
| `X-PB-Context-Distilled` | `context_distiller.py` | `true` nếu bộ lọc Smart Context đã chỉnh sửa payload; `false` nếu không. |
| `X-PB-Context-Profile` | `context_distiller.py` | Profile thực tế áp dụng (`off`, `balanced`, `weak_local`, `custom`). |
| `X-PB-Context-Tokens-Before` | `context_distiller.py` / `proxy.py` | Ước lượng token đầu vào trước khi lọc/nén. |
| `X-PB-Context-Tokens-After` | `context_distiller.py` / `proxy.py` | Ước lượng token đầu vào sau khi lọc/nén (trước khi gửi upstream). |
| `X-PB-Context-Saved-Pct` | `context_distiller.py` / `proxy.py` | Tỷ lệ `%` token tiết kiệm được (làm tròn 1 chữ số thập phân). |
| `X-PB-Context-Deduped-Tools` | `context_distiller.py` | Số kết quả tool trùng đã được gộp ở Stage 1. |
| `X-PB-Context-Enriched` | `context_distiller.py` | `true` nếu Stage 3 Auto-Enrich đã bơm thêm ngữ cảnh từ Project-Brain KB. |
| `X-PB-Context-Cached-Tokens` | `proxy.py` | Số token được upstream phục vụ từ KV/Prompt Cache. |
| `X-PB-Context-Cache-Hit-Pct` | `proxy.py` | Tỷ lệ `%` KV/Prompt Cache hit của request hiện tại. |
| `X-PB-Context-Compacted` / `X-PB-Context-Stage` | `context_compactor.py` | Xuất hiện khi vượt ngưỡng nén cứu hộ 60k (`Compacted: true` kèm stage nén). |

### 5.3. Lệnh kiểm chứng nhanh (placeholder — không chứa secret)

```bash
curl -sS -D - -o /tmp/pb_check.json \
  "http://<SERVER_IP>:8090/v1/chat/completions" \
  -H "Authorization: Bearer <YOUR_GATEWAY_KEY>" \
  -H "X-PB-Project-Id: <project_id>" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "ges-coder-fast",
    "temperature": 0,
    "max_tokens": 64,
    "stream": false,
    "messages": [{"role": "user", "content": "Ping check — reply OK."}]
  }' | grep -iE "^(HTTP/|x-pb-context-)"
```

*Kiểm chứng lại số liệu gốc:* đối chiếu bất kỳ lúc nào với [`gateway_ab_benchmark_report.md`](../reports/gateway_ab_benchmark_report.md), [`gateway_ab_benchmark_report.json`](../reports/gateway_ab_benchmark_report.json), và [`mcp_vs_direct_benchmark_report.json`](../reports/mcp_vs_direct_benchmark_report.json).
