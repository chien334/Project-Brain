# Bộ Quy Tắc Sinh Test Case Vượt Biên & Ngoài Giới Hạn (QC Boundary Generation Rules v1.0.0)

Tài liệu này mô tả **8 nhóm quy tắc bắt buộc (`B1`–`B8`)** được tích hợp trực tiếp vào engine sinh test case tự động của Project-Brain (`src/projectbrain/graphify_engine/qc_uat.py`), REST API (`/qa/*`), bộ phân tích heuristic offline, và Sanity Validator Rule 6.

Mục tiêu: **mọi đợt sinh test case (LLM lẫn offline heuristic)** không chỉ kiểm thử *happy path* mà luôn tự động bao phủ kịch bản **vượt biên (boundary / out-of-bounds)**, **dữ liệu bất thường (negative)**, **bảo mật (security)** và **khả năng chịu lỗi (resilience)**.

---

## 1. Cách tra cứu quy tắc qua API

QC / BA / PM có thể lấy danh sách quy tắc chính tắc (kèm tóm tắt 6 rule của Sanity Validator) bằng endpoint:

```http
GET /qa/generation-rules
GET /qa/generation-rules?project_id=<project_id>
```

- **Quyền truy cập**: tối thiểu `reader`, **chặn** tài khoản `client` (`portal:only` → HTTP `403`).
- `project_id` là tham số tùy chọn. Nếu truyền vào, hệ thống kiểm tra quyền truy cập project đó.
- Phản hồi trả về:
  - `version`: `"1.0.0"`
  - `total_rules`: `8`
  - `rule_ids`: danh sách mã quy tắc `B1`..`B8`
  - `rules`: chi tiết từng quy tắc (`id`, `short_code`, `title`, `title_vi`, `category`, `priority`, `mandatory`, `summary`, `checks`, `trigger_keywords`, `expected_signals`)
  - `validator_rules`: tóm tắt 6 quy tắc hậu kiểm (`validator_rule_count: 6`)

---

## 2. 8 Quy Tắc Bắt Buộc (`B1`–`B8`)

| Mã | ID | Nhóm (`category`) | Tóm tắt kiểm thử vượt biên |
| --- | --- | --- | --- |
| **B1** | `B1_NUMERIC_AND_SIZE_LIMITS` | `boundary` | Giá trị biên chính xác `0`, `1`, `N-1`, `N` (chấp nhận), `N+1` (từ chối/giới hạn). Ví dụ: `200,000` vs `200,001` ký tự, `2,000` vs `2,001` dòng, `< min` / `> max`, số âm, `NaN`, `Inf`, payload vượt `max_mb` (HTTP `413`/`400`). |
| **B2** | `B2_EMPTY_NULL_AND_MALFORMED` | `negative` | Body/file rỗng (`0 byte`), ID chỉ chứa khoảng trắng (`"   "`), trường bắt buộc `null` hoặc bị thiếu, sai kiểu JSON/MIME type, archive/PDF bị cắt cụt hoặc hỏng (trả `400`/`415`/`422`, không lỗi `500`). |
| **B3** | `B3_ENCODING_UNICODE_AND_LENGTH` | `boundary` | UTF-8 BOM (`EF BB BF`), CP932/Shift-JIS, dấu tiếng Việt (NFC/NFD), ký tự NUL (`\x00`), tên sheet Excel `> 31` ký tự & trùng tên sau khi cắt ngắn, giả mạo BiDi/RTL (`U+202E`) và NFKC homoglyph. |
| **B4** | `B4_UPLOAD_MACRO_AND_ARCHIVE` | `security` | Tệp Office chứa macro (`.docm`, `.xlsm`, `.pptm`, `vbaProject.bin` ẩn trong `.docx`/`.xlsx`), Excel 4.0 `xl/macrosheets/`, `[Content_Types].xml`, `*.rels`, `embeddings/`, Zip-Slip (`../../`), Zip-bomb và XXE / Billion Laughs. |
| **B5** | `B5_INJECTION_AND_CWE1236` | `security` | Formula injection CWE-1236 (`=CMD\|...`, `+1+1`, khoảng trắng/NBSP/`\n` + `=`, ký tự pipe `\|`, dấu bằng toàn chiều rộng `＝`), XSS/HTML injection, SQLi, phá vỡ delimiter prompt-injection và expression RCE (`__import__`, `eval`). |
| **B6** | `B6_RBAC_IDOR_AND_TENANT_ISOLATION` | `security` | Chưa xác thực (`401`), sai vai trò / tài khoản `client` (`403`), vai trò bị hạn chế (`reader`/`auditor`/`trainee`) cố tình ghi dữ liệu (`403`), IDOR chéo tenant (ID dự án khác hoặc bỏ trống `project_id`), thiếu capability (`uat:write`, `doc:write`), và M9 doc ACL chặn trước khi đọc nội dung (zero leakage). |
| **B7** | `B7_CONCURRENCY_IDEMPOTENCY_AND_RACE` | `boundary` | Ghi song song đồng thời (`set-default`, giải quyết xung đột, merge Golden Suite), retry trùng lặp phải idempotent (không sinh bản ghi/set/execution trùng), và xung đột khóa lạc quan trả HTTP `409 Conflict`. |
| **B8** | `B8_RESILIENCE_TIMEOUT_AND_PARTIAL_FAILURE` | `negative` | Chạm giới hạn rate-limit (`429` + header `Retry-After`), client ngắt kết nối SSE giữa chừng (hủy tác vụ sạch sẽ), lỗi LLM giữa stream phục hồi cục bộ không rò rỉ bí mật, token shield bị hỏng fallback an toàn, và fallback offline trung thực. |

---

## 3. Cơ chế áp dụng tự động trong hệ thống

### 3.1. Sinh test case bằng LLM (`suggest_testcases_from_diff`)
- Cả `suggest_testcases_from_diff()` và hai endpoint REST:
  - `POST /qa/suggest-testcases-from-diff`
  - `POST /qa/generate-testcases`
  đều có cờ `include_boundary_rules: bool = True` (**mặc định bật**).
- Khi bật, hàm `format_boundary_rules_prompt()` chèn khối quy tắc `B1`–`B8` vào prompt gửi LLM, giữ nguyên cơ chế bọc dữ liệu tài liệu bằng `<pb_doc_nonce_...>` để chống prompt injection.
- Phản hồi API luôn bổ sung trường mở rộng:

```json
"boundary_rules_applied": {
  "enabled": true,
  "version": "1.0.0",
  "rule_ids": [
    "B1_NUMERIC_AND_SIZE_LIMITS",
    "B2_EMPTY_NULL_AND_MALFORMED",
    "B3_ENCODING_UNICODE_AND_LENGTH",
    "B4_UPLOAD_MACRO_AND_ARCHIVE",
    "B5_INJECTION_AND_CWE1236",
    "B6_RBAC_IDOR_AND_TENANT_ISOLATION",
    "B7_CONCURRENCY_IDEMPOTENCY_AND_RACE",
    "B8_RESILIENCE_TIMEOUT_AND_PARTIAL_FAILURE"
  ]
}
```

### 3.2. Sinh test case offline / heuristic (`_extract_unit_testcases_heuristic`)
- Khi không có LLM key, khi `use_llm=false`, hoặc khi LLM lỗi, engine fallback sang heuristic đa ngôn ngữ (EN/VI/JA).
- Nếu `include_boundary_rules=True`, heuristic tự quét từ khóa kích hoạt trong từng unit/diff để sinh thêm các test case vượt biên cụ thể (`priority="P1"`, `category="boundary"` | `"negative"` | `"security"`, gắn tag `rule:B<x>_...`), tối đa 3 rule khớp mạnh nhất mỗi unit và luôn tuân thủ `max_cases`.
- Ví dụ:
  - Tài liệu có `upload` / `.xlsx` / `.docx` / `pdf` → tự sinh case **B4** (macro, Zip-Slip, Zip-bomb, XXE, oversized).
  - Tài liệu có `export` / `.csv` / `prompt` / `sql` / `html` → tự sinh case **B5** (CWE-1236, XSS, SQLi, prompt-injection, RCE).
  - Tài liệu có `auth` / `role` / `acl` / `tenant` → tự sinh case **B6** (`401`/`403`/IDOR/M9 deny-before-read).
  - Tài liệu có `limit` / `max` / `rows` / `fee` / `cap` → tự sinh case **B1** (`0`, `1`, `N-1`, `N`, `N+1`, `NaN`, `Inf`).

### 3.3. Hậu kiểm Sanity Validator — Rule 6 (`missing_boundary_or_negative_coverage`)
Hàm `validate_generated_testcases()` giữ nguyên 5 quy tắc cũ (`MISSING_EXPECTED_RESULT`, `EMPTY_STEPS`, `NEGATIVE_STEP_CONTRADICTION`, `DUPLICATE_TESTCASE_TITLE`, `CAP_BOUNDARY_CHECK_HINT`) và bổ sung **Rule 6** ở mức toàn bộ test suite:
- Chỉ kích hoạt khi số lượng test case sinh ra `>= 2`.
- Kiểm tra xem có ít nhất 1 test case mang `category`/`tags` thuộc nhóm `boundary`/`negative`/`security`/`edge` hoặc chứa từ khóa biên (`boundary`, `vượt biên`, `limit`, `invalid`, `negative`, `400`, `401`, `403`, `429`, `empty`, `null`, `overflow`, `concurrent`, `injection`, `macro`, `cwe`, `unauthorized`, `max`, `min`, `timeout`, `n+1`, `không hợp lệ`, `quá giới hạn`, `trùng lặp`).
- Nếu không có, validator **không xóa hoặc làm hỏng** test case nào mà thêm một cảnh báo không phá hủy vào `sanity_warnings`:
  - `intent_id`: `"__SUITE__"`
  - `code`: `"missing_boundary_or_negative_coverage"`
  - `severity`: `"warning"`

---

## 4. Giới hạn tốc độ bảo vệ chi phí LLM (`SEC-P123-07`)

Cả hai endpoint `POST /qa/suggest-testcases-from-diff` và `POST /qa/generate-testcases` khi `use_llm=true` đều đi qua bộ giới hạn trượt `_qa_llm_rate_limiter` (`SlidingWindowRateLimiter`, bucket `"qa_llm_generation"`):
- Cấu hình qua biến môi trường `PB_QA_LLM_RATE_LIMIT` (mặc định **`20` lượt / `60` giây** cho mỗi user/IP).
- Vượt ngưỡng trả HTTP **`429 Too Many Requests`** kèm header **`Retry-After`**.
- Các lượt gọi `use_llm=false` (thuần heuristic offline) không tiêu hao hạn mức LLM.
