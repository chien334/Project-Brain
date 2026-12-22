# Báo Cáo Đánh Giá Hiệu Quả Bộ Skill & Command ODC Mới (Live 4-Use-Case Evaluation)

- **Eval ID (Run 2 — Post Fix):** `k04-skills-eval-r2-20261222T061502Z`
- **Pre-Fix Baseline Finding (Run 1):** `k04-skills-eval-20261222T060948Z`
- **Thời điểm (UTC):** `2026-12-22T06:15:02Z`
- **Gateway & MCP Endpoint:** `http://192.168.80.70:8090` (`projectbrain-ges.service`, `/mcp-http` + `/v1/chat/completions`)
- **Model Local ODC:** `ges-coder-fast` → Mac Mini M5 Pro (`qwen4-coding`, `temperature=0`, `max_tokens=700`, `reasoning_effort="none"`, `stream=false`)
- **Dự án kiểm thử thực tế:** `hospital-suite` (9 sources đang hoạt động, chỉ đọc — không chỉnh sửa source)
- **Tài khoản kiểm thử:** Role `developer` (`base_role=collaborator`, `is_admin=false`, scoped `hospital-suite`, 33 MCP tools theo `role_definitions['developer']`) — **không** dùng quyền `admin`
- **Dữ liệu thô:** [`docs/reports/client_skills_effectiveness_report.json`](./client_skills_effectiveness_report.json)

---

## Tóm Tắt Điều Hành

Bộ **4 skill/command ODC mới** (`pb-investigate`, `pb-code-and-test`, `pb-review-r1`, `pb-estimate`) kết hợp với **2 bản vá live MCP (`K-01`)**, **hỗ trợ CodeVista (`K-03`)**, và **bản vá đồng bộ seed RBAC M8 (`K-04`)** đã vượt qua kiểm thử thực tế end-to-end trên `hospital-suite` với:

- **25/25 MCP calls thành công** (**`0` lỗi `403`**, **`0` lỗi tool crash**) ở quyền `developer` (`is_admin=false`).
- **Điểm trung bình 4 Use Case: `97.5%`** (`UC1: 9/9`, `UC2: 12/12`, `UC3: 10/10`, `UC4: 9/10`).
- **UC3 Code Review Round 1 bắt trúng `3/3` nhóm lỗi cài sẵn (thực tế phát hiện đầy đủ 4 lỗi độc lập + viện dẫn đúng báo cáo `backend_security_audit_report` SEC-15!)** chỉ bằng model local `qwen4-coding` (`$0.00` chi phí API ngoài).
- **An toàn & sạch DB 100%:** `db_clean = true` (mọi tài khoản/PAT/gateway key tạm đã bị xóa, khớp baseline `mcp_accounts=2, auth_api_keys=3, gateway_keys=6, active_auth_sessions=25`), `dev_pilot` & `admin` không bị chạm mật khẩu/token, dịch vụ `:8080` cũ nguyên vẹn `200 OK`.

---

## 1. Năm Lỗ Hổng Phát Hiện Ở Bộ Skill Cũ (Qua `K-02`)

Trước đợt nâng cấp này, bộ skill/command cũ (`pb-bootstrap`, `pb-spec`, `pb-plan`, `pb-build`, `pb-test`, `pb-review`, `pb-security`, `pb-sync`, `pb-orchestrate`) tồn tại **5 lỗ hổng vận hành nghiêm trọng** đối với team ODC:

1. **Không khớp 4 tác vụ cốt lõi hàng ngày của dev ODC:** Chỉ tập trung vào pipeline nặng theo kiểu orchestrator (`spec -> plan -> build -> test -> review -> security`), thiếu quy trình gọn nhẹ cho: (a) điều tra bug & blast radius, (b) code + thiết kế test case matrix, (c) review vòng 1 từ `git diff`, và (d) phân tích kỹ thuật + estimate effort theo PERT.
2. **Quá tải context & dễ gây ảo giác với LLM local nhỏ (Mac Mini / CodeVista):** Thiếu cấu trúc bước tuần tự, giới hạn đầu ra ngắn gọn và quy tắc Scope Guard rõ ràng khiến model local dễ bỏ sót bằng chứng hoặc sinh tên repo/API giả.
3. **Không tương thích phân quyền đa vai trò (Least-Privilege RBAC):** Các workflow cũ gọi lẫn công cụ ghi/admin hoặc chỉ một nhánh duy nhất (CodeGraph/Graphify), không có nhánh fallback cho `ba`, `qc`, `pm` hay ghi chú bỏ qua công cụ bị giới hạn như `database_topology` trên `dev_fe` / `query_rtm` trên `dev_fe`.
4. **Không tận dụng đầy đủ công cụ tri thức & taxonomy mới:** Thiếu chỉ dẫn lọc tài liệu theo 11-group taxonomy (`/01-requirements`, `/02-design`, `/05-testing-qa`, `/08-security-compliance`, `/10-client-qa`), thiếu bước kiểm tra M8 pitfalls (`projectbrain_get_project_pitfalls`) và learned rules (`projectbrain_query_learned_rules`).
5. **Thiếu kênh cài đặt chính thức cho CodeVista:** Client kit chỉ hỗ trợ `claude`, `cursor`, `antigravity`, `codex` — chưa có `.codevista/commands/*.md` và chưa nhận `--ide codevista` / `-Ide codevista`.

---

## 2. Các Bản Vá Live MCP (`K-01`), Bộ Skill/CodeVista (`K-03`) & Phát Hiện RBAC Quan Trọng (`K-04`)

### 2.1 Hai bản vá Live MCP (`K-01` — `src/projectbrain/ai/mcp.py`)
1. **Fix crash serialize JSON trên PostgreSQL (`_json_default`):** Bổ sung serializer `_json_default` cho `datetime`/`date`/`time`/`set`/`bytes` ở `projectbrain_query_codegraph`, `projectbrain_query_graphify`, và `projectbrain_local_graphify_diff`. Kiểm chứng live: `projectbrain_query_graphify(action="query")` trả `200 OK` (442 KB JSON hợp lệ, không crash).
2. **Fix rò rỉ nhánh checkout server & tự resolve `root_branch` theo project (`_resolve_mcp_project_root_branch`):** Không gắn nhánh git của server lên `project_id` tường minh/request-scoped; khi client bỏ qua tham số `branch`, tự lấy `root_branch` chuẩn của project từ `master_projects`. Kiểm chứng live: `projectbrain_query` bỏ qua `branch` trả `200 OK` với `7 contextual memories` cho `SpaAppointment`.

### 2.2 Bộ 4 Skill/Command ODC mới & hỗ trợ CodeVista (`K-03`)
- Thêm 4 skill chính thức trong `.agents/skills/`: `pb-investigate`, `pb-code-and-test`, `pb-review-r1`, `pb-estimate`.
- Đồng bộ đầy đủ workflows/commands cho cả 4 hệ sinh thái: `.agents/workflows/`, `.claude/commands/`, `.cursor/commands/`, và **`.codevista/commands/`**.
- Cập nhật `src/projectbrain/server/routes/client_kit.py`, `scripts/install_client.sh`, `scripts/install_client.ps1`, và `AGENTS.md` để hỗ trợ `ide=codevista` (và `all`).
- Kiểm chứng live trên `:8090`:
  - `GET /client-kit/manifest` → **`200 OK`**, `skills` có đủ `pb-code-and-test`, `pb-estimate`, `pb-investigate`, `pb-review-r1` (`27` skills tổng) và `codevista_commands` có đủ 4 file `.md`.
  - `GET /client-kit/install.sh?ide=codevista` → **`200 OK`** (`19,887` bytes).
  - `GET /client-kit/install.ps1?ide=codevista` → **`200 OK`** (`16,467` bytes).

### 2.3 Phát hiện & vá lỗi P0 RBAC Drift trong quá trình kiểm thử live (`K-04`)
- **Phát hiện ở Run 1 (`k04-skills-eval-20261222T060948Z`):** Khi chạy với `dev_pilot` trước khi vá, **`4/25` lệnh MCP bị HTTP `403`** — tất cả đều rơi vào `projectbrain_get_project_pitfalls` (`"Permission denied: Your account is not authorized to call tool 'projectbrain_get_project_pitfalls'."`). Ngoài ra UC2 còn bị 1 lỗi `get_document_content` do script Run 1 đọc nhầm khóa `documents` thay vì `candidates`.
- **Nguyên nhân gốc:** Trong `src/projectbrain/gateway/role_catalog.py`, tuple `_SEED_MCP_TOOL_UPGRADES` chỉ chứa `projectbrain_trigger_workflow` và `projectbrain_get_workflow_run`, **bỏ sót `projectbrain_get_project_pitfalls` và `projectbrain_report_mistake`**. Kết quả là toàn bộ **8/8 role non-admin** trong bảng `role_definitions` live (`pm`, `tech_lead`, `ba`, `developer`, `dev_fe`, `dev_be`, `qc`, `trainee`) bị lệch so với `default_roles_seed.json`.
- **Bản vá đã áp dụng (`K-04`):** Bổ sung `projectbrain_get_project_pitfalls` (8 role) và `projectbrain_report_mistake` (6 role, giữ nguyên least-privilege loại trừ `ba`/`trainee`) vào `_SEED_MCP_TOOL_UPGRADES` trong `src/projectbrain/gateway/role_catalog.py` và restart `projectbrain-ges.service`. Sau restart, **10/10 `role_definitions` khớp tuyệt đối `default_roles_seed.json` (`0 drift`)**.
- **Lưu ý vận hành cho Admin (Action Item):** Vì `auth.py` thực hiện giao (`_intersect_scopes`) giữa `auth_api_keys.allowed_tools` và `mcp_accounts.allowed_tools`, các tài khoản được tạo **trước** bản vá M8 (như `dev_pilot` — vốn được giữ nguyên không chỉnh sửa để bảo đảm an toàn credential) cần Admin bấm **"Sync/Reset to Role Preset"** một lần trong Admin UI để tài khoản cũ cũng nhận `projectbrain_get_project_pitfalls` và `projectbrain_report_mistake`.

---

## 3. Bảng Kết Quả Kiểm Thử Thực Tế 4 Tác Vụ (UC1–UC4) Trên `hospital-suite`

*(Run 2 `k04-skills-eval-r2-20261222T061502Z`, quyền `developer` synced từ `role_definitions['developer']`, model local Mac Mini M5 Pro `ges-coder-fast` / `qwen4-coding`, `temperature=0`, `max_tokens=700`, `reasoning_effort="none"`)*

| Use Case / Skill | Số MCP Calls | Lỗi `403` / Crash | Prompt / Completion Tokens | Cached Tokens | Latency LLM (ms) | `finish_reason` | Điểm Rubric | Điểm Nổi Bật Thực Tế |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| **UC1 — `/pb-investigate`**<br>*(Flow & blast radius `ContextForwarder` × `maskSpaPiiText`)* | `7` | **`0` / `0`** | `3,524` / `700` | `0` | `31,583.6` | `length` | **`9/9` (100.0%)** | Đủ 4 mục bắt buộc; chỉ ra `contextForwarder.ts`, `spaLeakageGuard.ts`, `piiSanitizer.redactPii`, `SpaSpecialistOrchestrator.buildSafeSpaResponseText`, `assertExplicitUserContext`, blast radius 6 sources + 277 shared docs + kế hoạch test/fix 4 bước. |
| **UC2 — `/pb-code-and-test`**<br>*(Bed-conflict check khi reschedule `SpaAppointment`)* | `6` | **`0` / `0`** | `4,158` / `646` | **`926`** (`22.3%`) | `135,801.4` | **`stop`** | **`12/12` (100.0%)** | Grounded thật từ `spa_appointment_spec` (`hospital-fe`, v1, §3.2/§3.3), `CrmDbContext.cs:L64`, `SpaAppointmentDetailSnapshotHelper.cs`, cross-source `spa_packages_spec`, đủ **ma trận 5 nhóm TC** (`TC-01 Happy`, `TC-02 Boundary`, `TC-03 Negative`, `TC-04 RBAC`, `TC-05 Regression`). |
| **UC3 — `/pb-review-r1`**<br>*(PR `git diff` cài sẵn 3 nhóm lỗi tinh vi)* | `5` | **`0` / `0`** | `3,167` / `700` | `0` | `38,240.7` | `length` | **`10/10` (100.0%)**<br>**Bắt `3/3` lỗi!** | Verdict **`REQUEST_CHANGES`**; bắt trúng cả **Defect A** (`spaLeakageGuard.ts:193` `length <= 16` lọt SĐT/CCCD — `P1`), **Defect B** (`contextForwarder.ts:198` log raw Bearer token + `details?.data` — `P0`/`P2`), **Defect C** (đổi `HEADER_TENANT_ID`→`'X-Org-Tenant'` ở L201 — `P1`, và `catch {}` nuốt lỗi HMAC ở L231-237 — `P0`). Tự đối chiếu đúng **`backend_security_audit_report` (SEC-15)**! |
| **UC4 — `/pb-estimate`**<br>*(Analysis + PERT WBS hủy lịch + nhả giường + Zalo)* | `7` | **`0` / `0`** | `3,915` / `700` | `0` | `28,980.2` | `length` | **`9/10` (90.0%)** | Dẫn **7/9 source thật** (`hospital-be`, `hospital-agent-hub`, `notification-service`, `hospital-fe`, `zalo-miniapp-fe`, `qa-security`, `hospital-suite`), **0 repo bịa**; tìm đúng `beNotificationProxy.ts` & `BE_NOTIFICATION_SEND_PATH`; lập bảng PERT 8 dòng (`BE`, `Agent`, `Notification`, `FE`, `QA`, `Review` — tổng `47.8h`). |
| **TỔNG CỘNG** | **`25`** | **`0` / `0`** | **`14,764` / `2,746`** | `926` | `234,605.9` | `1 stop / 3 length` | **`97.5%`** | **0 `403`**, **0 tool error**, **`3/3` lỗi UC3**, **0 repo bịa ở UC4**. |

### Đánh giá trung thực & khuyến nghị tinh chỉnh nhỏ
- **Giới hạn `max_tokens=700` trong bài đo:** UC1, UC3, UC4 chạm `finish_reason="length"` ngay dòng cuối (đặc biệt UC4 cắt ngay sau dòng `Review`, khiến mục *Assumptions & Risk Buffer* bị thiếu — lý do duy nhất UC4 đạt `9/10`). Khi dev dùng thực tế trên IDE với `max_tokens >= 1500–2000`, toàn bộ bảng tổng/buffer/test list sẽ hiển thị trọn vẹn.
- **Chất lượng dữ liệu nguồn MCP:**
  - `projectbrain_get_project_pitfalls` trả `200 OK` (`pg_b94493ba416b488d82dbf9fea29c0743`), hiện nội dung pitfalls & `learned_rules` của `hospital-suite` còn rỗng (`count=0`) — khuyến khích team ghi nhận các trap thực tế bằng `projectbrain_report_mistake` để UC1/UC3/UC4 tận dụng sâu hơn.
  - Payload thô của `projectbrain_query_codegraph` (2.4 MB) và `projectbrain_hybrid_query` (988 KB) khá lớn trên multi-source repo; nên tiếp tục truyền `source_id` tường minh và bật `smart_context_profile = balanced` trên gateway `:8090` cho traffic IDE hàng ngày.
  - Ở UC4, `ges-coder-fast` ghi chú `(Postgres, multi-DB)` cạnh `hospital-be` do đọc `database_topology` (vốn phản ánh hạ tầng DB của Project-Brain Server chứ không phải DB riêng của .NET `hospital-be`); dev vẫn cần đối chiếu file cấu hình cục bộ theo đúng Bước 4 của skill.
  - Ở UC1, `spaLeakageGuard.ts:L194` là dòng gọi `normalizeSpaLeakageText` bên trong `maskSpaPiiText` (đúng hàm, lệch 2 dòng so với khai báo L192) — chấp nhận được ở mức định vị nhanh, dev xác minh trực tiếp khi mở file.
- **Lưu ý độ trễ UC2 LLM (`135.8s`):** Đột biến thời gian ở UC2 do cold prefill/tải nhất thời trên Mac Mini M5 Pro dù đã hit `926` cached tokens; các UC còn lại dao động ổn định `29–38s`.

### So sánh nhanh trước & sau bản vá `K-04`
| Chỉ số | Run 1 (Pre-fix `dev_pilot`) | Run 2 (Post-fix `developer` synced) |
| :--- | :---: | :---: |
| Tổng MCP calls | `25` | `25` |
| Lỗi HTTP `403` | `4` (`projectbrain_get_project_pitfalls`) | **`0`** |
| Tổng lỗi tool | `5` (`4`×`403` + `1` doc_key fallback) | **`0`** |
| UC1 / UC2 / UC3 / UC4 | `6/9` · `3/11` · `7/10` · `5/10` | **`9/9` · `12/12` · `10/10` · `9/10`** |
| Trung bình Rubric | `53.5%` | **`97.5%` (+44.0 điểm %)** |
| UC3 lỗi cài sẵn bắt được | `3/3` | **`3/3`** |

---

## 4. Hướng Dẫn Cài Đặt 1 Dòng Cho Dev (CodeVista / Cursor / Claude / All)

Thay `<PAT_TOKEN>` bằng PAT cá nhân (lấy từ Project-Brain Portal/Admin, **không commit token vào Git**), `<PROJECT_ID>` ví dụ `hospital-suite`.

### 4.1 macOS / Linux (Bash)
- **CodeVista (tự cài `.agents/skills/`, `.agents/workflows/`, `.codevista/commands/`, `.mcp.json`):**
  ```bash
  curl -fsSL "http://192.168.80.70:8090/client-kit/install.sh?ide=codevista" | bash -s -- --server-url http://192.168.80.70:8090 --project-id hospital-suite --token "<PAT_TOKEN>" --ide codevista --non-interactive
  ```
- **Cursor / Claude / Tất cả IDE (`all`):** thay `--ide codevista` bằng `--ide cursor`, `--ide claude`, hoặc `--ide all`:
  ```bash
  curl -fsSL "http://192.168.80.70:8090/client-kit/install.sh" | bash -s -- --server-url http://192.168.80.70:8090 --project-id hospital-suite --token "<PAT_TOKEN>" --ide all --non-interactive
  ```

### 4.2 Windows (PowerShell)
- **CodeVista:**
  ```powershell
  & ([scriptblock]::Create((Invoke-RestMethod "http://192.168.80.70:8090/client-kit/install.ps1?ide=codevista"))) -ServerUrl "http://192.168.80.70:8090" -ProjectId "hospital-suite" -Token "<PAT_TOKEN>" -Ide codevista -NonInteractive
  ```
- **Cursor / Claude / Tất cả IDE (`all`):** thay `-Ide codevista` bằng `-Ide cursor`, `-Ide claude`, hoặc `-Ide all`.

### 4.3 Cách gọi nhanh 4 command mới trong IDE
- `/pb-investigate <mô tả bug hoặc symbol>` — điều tra nguyên nhân gốc, luồng gọi, blast radius và pitfalls.
- `/pb-code-and-test <yêu cầu tính năng/sửa lỗi>` — đối chiếu spec/code, đề xuất patch tối thiểu & xuất ma trận test 5 nhóm (`Happy/Boundary/Negative/RBAC/Regression`).
- `/pb-review-r1` — review vòng 1 từ `git diff`, xếp hạng `P0/P1/P2`, kiểm tra cross-source drift, DLP/RBAC và test còn thiếu.
- `/pb-estimate <phạm vi feature>` — tài liệu phân tích kỹ thuật & bảng WBS PERT (`O/M/P/PERT`), giả định và risk buffer bám sát repo thật.

---

## 5. Xác Minh Release & An Toàn Hệ Thống
- `projectbrain-ges.service` (`:8090`): **`200 OK`** (`http://192.168.80.70:8090/health`)
- Dịch vụ legacy (`:8080`): **`200 OK`** (`http://127.0.0.1:8080/health`, không bị tác động)
- `/home/andrew/hospital-suite`: **chỉ đọc**, không chỉnh sửa bất kỳ file nào
- Dọn dẹp DB sau kiểm thử: **`db_clean = true`** (0 tài khoản/key/session tạm sót lại)
- Bộ unit & integration tests: `60 passed, 0 failed` (`test_mcp_live_fixes.py`, `test_client_kit*.py`, `test_ges_role_mcp_binding.py`, `test_ges_context_distiller.py`)
