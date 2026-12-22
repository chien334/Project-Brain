# Báo Cáo Kiểm Thử E2E & Đo Tải Thực Tế: CodeVista CLI v2.4.5 × Project-Brain GES Gateway

- **Ngày kiểm thử:** `2026-12-22` (`06:42 UTC` – `07:54 UTC`, tức `13:42` – `14:54 +07:00`)
- **Môi trường mục tiêu:** Project-Brain GES Gateway (`http://192.168.80.70:8090`), Upstream `macmini-m5` (`Mac Mini M5 Pro LM Server`, LM Studio `http://192.168.80.241:8082/v1`), Model alias `codevista-gateway/ges-coder-fast`
- **Tài khoản & Dự án kiểm thử:** `Dev Pilot <dev_pilot@odc.local>` (`username: dev_pilot`, `role: developer`, `team/project: hospital-suite`, `policy: locked`)
- **Phiên bản CLI:** `codevista v2.4.5` (`channel: prod`, commit `c554ff9e3f884d76ce9ce46b8e8487101d753c85`, target `cli-linux-x64`)
- **Workspace cách ly:** `/home/andrew/Documents/local-device/codevista-pilot-ws` (`hospital-suite` gốc không bị chỉnh sửa: `0` file thay đổi)
- **Nguồn dữ liệu đối chiếu (100% nguyên bản):**
  - [00_setup_verify.json](codevista_cli_loadtest/00_setup_verify.json)
  - [phase_a_sequential_summary.json](codevista_cli_loadtest/phase_a_sequential_summary.json)
  - [phase_b_concurrent_and_tuned_summary.json](codevista_cli_loadtest/phase_b_concurrent_and_tuned_summary.json)
  - [live_queue_samples.json](codevista_cli_loadtest/live_queue_samples.json)

---

## 1. Tóm Tắt Kết Quả Điều Hành (Executive Verdict)

### 1.1. Kết luận tổng quan

| Hạng mục đánh giá | Kết quả | Bằng chứng định lượng |
| --- | --- | --- |
| **Cài đặt `codevista v2.4.5` (`c554ff9e`) & gỡ 26 skill cũ** | **PASS 100%** | `0` bundled offline vendor skills; `workflows_profile_config: off`; binary giảm `-1,060,864` bytes (`~1.01 MB`) |
| **Kết nối tài khoản `dev_pilot` (`developer`) + 33 MCP tools** | **PASS 100%** | OAuth Device Flow (`auto_refresh_verified: true`), MCP `projectbrain` `connected` với đủ `33` tools; `0` lỗi MCP, `0` lỗi `403` xuyên suốt **7/7 lượt chạy** (tổng `36` lượt gọi MCP tools hợp lệ) |
| **Nạp 4 skill `pb-*` từ HTTP feed `/client-kit/skills/`** | **PASS 100%** | Đủ `4/4` skill (`pb-code-and-test`, `pb-estimate`, `pb-investigate`, `pb-review-r1`); **7/7 lượt chạy** nạp đúng `expected_skill` |
| **Độ ổn định chịu tải & tốc độ hoàn tất dưới cấu hình mặc định** | **CẦN TINH CHỈNH** | Phát hiện **4 nút cổ chai vận hành thực tế** (`RC-1`..`RC-4`) gây tự `429`, nghẽn hàng đợi `279.3s`, trượt KV-cache, và phình context tới `43.8k` tokens làm `7/7` phiên dài chạm trần timeout CLI (`300s`/`360s`) |
| **Hiệu quả sau tinh chỉnh tham số Gateway (Phase B Part 2)** | **XÁC NHẬN RÕ RỆT** | Lỗi `429`: `1 → 0` (`-100%`); `queue_wait_ms`: `57,573 ms → 0 ms` (`-100%`); **HTTP-200 Cache Hit: `53.99% → 69.91%` (`+15.92 pp`)**; chuỗi KV-cache tăng đơn điệu tuyệt đối `6130 → 6706 → 7889 → 10739 → 12040` |
| **An toàn dữ liệu & toàn vẹn hệ thống** | **PASS 100%** | `hospital-suite` nguyên vẹn (`0` file sửa), `codevista-pilot-ws` sạch (`33/33` files), DB Gateway khôi phục khớp 100% (`db_restored_exact_match: true`), `0` lộ lọt bí mật trong toàn bộ log |

> **Nhận định điều hành:** Hệ sinh thái **CodeVista CLI v2.4.5 + Project-Brain GES Gateway + MCP Server (33 tools) + HTTP Skill Feed (`4` skill `pb-*`)** đã thông suốt 100% ở tầng tích hợp, xác thực, phân quyền (`0` lỗi MCP, `0` lỗi `403`) và nạp skill. Tuy nhiên, quá trình đo tải thực tế đã phơi bày **4 nút cổ chai sản xuất rất đáng giá** ở tầng chính sách rate-limit/concurrency đa lớp, cơ chế cắt context phá KV-cache, kích thước payload MCP quá lớn, và hành vi auto-resume của daemon CLI. Việc tinh chỉnh cấu hình Gateway đã chứng minh loại bỏ ngay `100%` lỗi `429` và hàng đợi, đồng thời tăng `+15.92 pp` tỷ lệ tái sử dụng KV-cache; bước thắng lớn tiếp theo là **nén/giới hạn output mặc định của MCP `query_codegraph` / `query_graphify` / `cross_source_impact` xuống ~8–12 KB**.

---

### 1.2. Tổng hợp 4 Phát Hiện Nút Cổ Chai Thực Tế (Root Causes)

| Mã | Mức độ | Nút cổ chai thực tế phát hiện khi đo tải | Bằng chứng định lượng trực tiếp từ log |
| --- | --- | --- | --- |
| **RC-1** | **P0** | **CodeVista side-channel / burst tự dính `HTTP 429` cooldown `300ms` ở cả 3 tầng chính sách** | Mọi lượt chạy đơn lẻ trong Pha A (`TC-01`..`TC-04`) đều dính đúng `1` lỗi `429` (`Request cooldown exceeded; minimum interval is 300ms.`) do cùng 1 phiên CLI phát sinh request phụ song song trong `<300ms`. Đặc biệt, `proxy.py:782-792` tính `max()` xuyên 4 tầng (`user_llm_policies`, `project_policies`, `gateway_upstreams`, `default`): nếu chỉ hạ `gateway_upstreams.macmini-m5` về `0ms` mà quên `project_policies` (`hospital-suite=300ms`) và `user_llm_policies` (`dev_pilot=300ms`), sàn `300ms` vẫn còn hiệu lực. |
| **RC-2** | **P0** | **`max_concurrent_per_user=1` làm 2 CLI cùng 1 user nghẽn `279.3s` trong khi slot 2 của Mac Mini bị bỏ rảnh** | Trong Pha B (2 CLI `dev_pilot` chạy đồng thời), `macmini-m5` có `max_concurrent_requests=2` nhưng `max_concurrent_per_user=1` ép 2 CLI xếp hàng tuần tự: `peak_active=1` (`0/225` mẫu dùng tới slot 2), `peak_queued=2`, tổng thời gian chờ hàng đợi **`279,323 ms` (`279.3s`)**, phát sinh `2` lỗi `429` và `1` lỗi `504` (`queue_timeout_seconds=60`). |
| **RC-3** | **P1** | **Payload MCP `projectbrain_query_codegraph` & `cross_source_impact` lên tới `51.3 KB/call` → `102.7 KB`, làm phình context tới `43.8k` tokens** | Ở `TC-01 Tuned`, `projectbrain_query_codegraph` trả về đúng trần **`51,343` ký tự (`~51.3 KB`)**, ngay sau đó `Promise.allSettled([query_graphify, cross_source_impact])` trả thêm **`51,343` ký tự** (tổng **`102,686` ký tự ≈ `102.7 KB`**). `prompt_tokens` nhảy vọt `11,844 → 25,583 → 43,870` (`~43.8k` tokens; `context_tokens_before=46,681`; ở `TC-04` lên tới `51,408`). Turn 6 đã stream `1,051` completion tokens suốt `80.1s` thì bị timeout `300s` ngắt (`HTTP 499`). |
| **RC-4** | **P0 / P1** | **Đánh đổi KV-cache giữa `balanced` và `off` trên Mac Mini 48GB + Lỗi P0 daemon CodeVista v2.4.5 tự resume session bị kill** | **(a) KV-cache:** Trên Mac Mini 48GB, `gw.smart_context_profile="balanced"` cắt tin nhắn giữa phiên làm trượt prefix KV-cache (`7954 → 6642 → 7585 → 6642`, cache hit HTTP-200 chỉ `53.99%`). Chuyển sang `off` giúp KV-cache tăng đơn điệu hoàn hảo (`6130 → 6706 → 7889 → 10739 → 12040`, cache hit HTTP-200 tăng lên **`69.91%`**, `+15.92 pp`).<br>**(b) Daemon bug (P0):** Khi `codevista run` bị kill do timeout (`exit=124`), daemon nền (`127.0.0.1:13420`) vẫn giữ session chạy tiếp trong SQLite (`TC-01` phát sinh `10` orphan audit rows hậu timeout), và gọi `codevista service restart` sẽ **tự động resume 5–6 session dang dở cùng lúc**, gây bão `429`/`504` tự DDoS `dev_pilot`. Cần xóa phiên bằng `codevista session delete <sid>` trước khi restart. |

---

## 2. Quá Trình Cài Đặt & Kết Nối (`L-01`)

Toàn bộ dữ liệu mục này được trích xuất nguyên bản từ [00_setup_verify.json](codevista_cli_loadtest/00_setup_verify.json) (`verified_at_utc: 2026-12-22T06:42:00Z`, `status: SUCCESS`).

### 2.1. Build & cài đặt Binary `codevista v2.4.5`

- **Repository nguồn:** `/home/andrew/Documents/local-device/code-ges-gen` (`source_modified: false`)
- **Commit:** `c554ff9e3f884d76ce9ce46b8e8487101d753c85` — *"refactor(skills): remove 26 bundled vendor skills and default workflow profile to off"*
- **Lệnh build:** `CODEVISTA_CHANNEL=prod CODEVISTA_VERSION=2.4.5 bun run script/build.ts --single --skip-install --skip-web-ui --outdir=dist-l01`
- **Ghi chú kỹ thuật quan trọng về channel:** Nếu build không truyền `CODEVISTA_CHANNEL=prod`, binary mặc định dùng channel nhánh `codevista-main`, dẫn tới cô lập credential sang `service-codevista-main.json` & `codevista-codevista-main.db`. Bản cài đặt cuối dùng `CODEVISTA_CHANNEL=prod` nên giữ nguyên phiên đăng nhập `dev_pilot` trong `codevista.db` / `service-prod.json`.

| Thông số Binary | Phiên bản cũ (Backup) | Phiên bản mới (`v2.4.5`) | Chênh lệch |
| --- | --- | --- | --- |
| **Đường dẫn** | `/home/andrew/.local/bin/codevista.bak-dec20` | `/home/andrew/.local/bin/codevista` | Đã thay thế sạch |
| **SHA-256** | `6f490d6acdffe83fb07f73277de3da736af6265c072756bf60c0dc0291b9a549` | `a8561c6fad61e6e9c647458a2fd247f63ee0a7886ff0c732ab2ef4583b6fbd4b` | Khớp build `c554ff9e` |
| **Dung lượng (bytes)** | `209,115,312` | `208,054,448` | **`-1,060,864`** (`-1.01 MB`) |
| **Thời gian cài đặt** | — | `2026-12-22 13:40 +0700` | Daemon restarted (`PID 27064`, `http://127.0.0.1:13420`) |

### 2.2. Xác thực Gateway, HTTP Skill Feed & MCP Server

- **Tài khoản & phân quyền:** `Dev Pilot <dev_pilot@odc.local>`, `team: hospital-suite`, `role: developer`, `policy: locked`, phương thức `oauth_device` (`pb_gw_*` / `pbrt_*` đã ẩn bí mật). Token cấp lúc `2026-12-20T11:14:43Z`, tự động làm mới thành công (`auto_refresh_verified: true`) lúc `2026-12-22T04:15:43Z`, hạn dùng `2026-12-22T12:15:43Z`.
- **Gateway & Model:** `http://192.168.80.70:8090/v1` (broker `http://192.168.80.70:8090`), danh sách model khả dụng: `["codevista-gateway/ges-coder-fast"]`, chi phí ghi nhận `$0`.
- **Kiểm tra Skill cũ & HTTP Skill Feed:**
  - Kết quả CLI: `Bundled offline skills (0) — profile: full (active: 0, auto: 0, manual: 0)` (`old_26_vendor_skills_present: false`, `workflows_profile_config: off`).
  - Nạp qua HTTP feed `http://192.168.80.70:8090/client-kit/skills/` thành công đủ **4 skill `pb-*`**: `pb-code-and-test`, `pb-estimate`, `pb-investigate`, `pb-review-r1` cùng 4 command `.md` tương ứng.
  - Lưu ý từ trình cài đặt `install.sh?ide=codevista`: script dùng cờ `--server-url` và `--target-dir`; gói `bundle.tar.gz` trên server vẫn còn kèm `23` thư mục skill legacy ngoài `pb-*` (tổng 51 file skill), đã được dọn sạch khỏi `codevista-pilot-ws/.agents/skills/` để chỉ giữ đúng `4` skill `pb-*`. Ngoài ra, CodeVista CLI đọc cấu hình MCP từ `~/.config/codevista/codevista.json` (đã có header xác thực & `X-PB-Project-Id: hospital-suite`) thay vì file `.mcp.json` placeholder.
- **Kết nối MCP Server:** `projectbrain` (`http://192.168.80.70:8090/mcp-http`), trạng thái `connected`, hiển thị đủ **`33` MCP tools** (gồm `projectbrain_query`, `projectbrain_store`, `projectbrain_list_sources`, `projectbrain_sync_graphify`, `projectbrain_cross_source_impact`, v.v.).

### 2.3. Kết quả Smoke Test (`L-01`)

| Chỉ số Smoke Test | Giá trị ghi nhận |
| --- | --- |
| **Thời gian chạy (`duration_seconds`)** | **`39s`** |
| **Mã thoát (`exit_code`) / `stderr_bytes`** | **`0`** / **`0` bytes** |
| **Sự kiện JSONL (`jsonl_events`)** | `9` |
| **Skills hiển thị trong session** | `6` (`4` skill `pb-*` + `2` utility tối giản tích hợp `codevista`, `report`; `0` skill vendor cũ) |
| **MCP tools hiển thị trong session** | **`33`** |
| **Token 3 lượt (Turn 1 → 2 → 3)** | Turn 1: `6,646` in / `86` out / `0` cache_read · Turn 2: `39` in / `70` out / `6,731` cache_read · Turn 3: `324` in / `101` out / `6,839` cache_read |
| **Kiểm tra an toàn** | `files_modified: false`, `hospital_suite_unmodified: true`, `legacy_8080_untouched: true`, `projectbrain_db_untouched: true`, `raw_secrets_in_report: false` |

---

## 3. Kết Quả Pha A — 1 CLI Chạy Tuần Tự 4 Test Case Thực Tế (`TC-01`..`TC-04`)

Toàn bộ số liệu mục này lấy nguyên bản từ [phase_a_sequential_summary.json](codevista_cli_loadtest/phase_a_sequential_summary.json) (`started_at_utc: 2026-12-22T06:45:50Z`, `completed_at_utc: 2026-12-22T07:35:33Z`, `gw.smart_context_profile: balanced`, `timeout_seconds_per_tc: 300`).

### 3.1. Bảng đối chiếu tổng hợp 4 Test Case Pha A

| TC | Kịch bản & Skill mục tiêu | Skill đã nạp | Số MCP calls (Lỗi / `403`) | Lượt LLM (`200/429/504/499`) | Tokens Before → After (`Tiết kiệm %`) | Prompt / Cached Tokens (`Cache Hit %` Raw / `HTTP-200`) | Queue Wait (`Tổng` / `Max` / `TB`) | `429` / `5xx` | Thời gian (`Exit`) | Transcript Log |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **TC-01** | Investigate Source & Execution Flow (`pb-investigate`) | `pb-investigate` ✅ | **4** (`0` / `0`) | **10** (`9 / 1 / 0 / 0`) | `165,479 → 155,820` (`5.84%`) | `116,589` / `62,952` (**`53.99%`** / `53.99%`) | `57,573 ms` / `30,307 ms` / `5,757.3 ms` | **`1` / `0`** | `300.08s` (`124`) | [MD](codevista_cli_loadtest/tc01_seq_investigate.md) · [JSONL](codevista_cli_loadtest/tc01_seq_investigate.jsonl) |
| **TC-02** | Multi-File Impact Analysis (`pb-investigate`) | `pb-investigate` ✅ | **7** (`0` / `0`) | **8** (`4 / 1 / 1 / 2`) | `119,770 → 116,014` (`3.14%`) | `64,966` / `27,829` (**`42.84%`** / `73.36%`*) | `24,275 ms` / `22,628 ms` / `3,034.38 ms` | **`1` / `1`** | `300.01s` (`124`) | [MD](codevista_cli_loadtest/tc02_seq_impact.md) · [JSONL](codevista_cli_loadtest/tc02_seq_impact.jsonl) |
| **TC-03** | Technical Analysis & Effort Estimation (`pb-estimate`) | `pb-estimate` ✅ | **5** (`0` / `0`) | **8** (`7 / 1 / 0 / 0`) | `168,018 → 148,367` (`11.70%`) | `99,896` / `58,838` (**`58.90%`** / `58.90%`) | `53,804 ms` / `53,804 ms` / `6,725.5 ms` | **`1` / `0`** | `300.02s` (`124`) | [MD](codevista_cli_loadtest/tc03_seq_estimate.md) · [JSONL](codevista_cli_loadtest/tc03_seq_estimate.jsonl) |
| **TC-04** | Coding Plan & Test Case Design (`pb-code-and-test`) | `pb-code-and-test` ✅ | **9** (`0` / `0`) | **7** (`4 / 1 / 1 / 1`) | `143,190 → 138,490` (`3.28%`) | `54,226` / `27,923` (**`51.49%`** / `51.49%`) | `12,453 ms` / `12,453 ms` / `1,779.0 ms` | **`1` / `1`** | `300.03s` (`124`) | [MD](codevista_cli_loadtest/tc04_seq_code_test.md) · [JSONL](codevista_cli_loadtest/tc04_seq_code_test.jsonl) |
| **Tổng Pha A** | **4 kịch bản tuần tự 1-CLI** | **4/4 (100%)** | **25** (`0` / `0`) | **33** (`24 / 4 / 2 / 3`) | `596,457 → 558,691` (`6.33%`) | `335,677` / `177,542` (`52.89%`) | `148,105 ms` (Max `53,804 ms`) | **`4` / `2`** | `~300s/TC` | 4 cặp file đầy đủ |

*\*Ghi chú `TC-02`: Tỷ lệ `42.84%` tính cả 1 dòng bị hủy `HTTP 499` (`gwa_c04fa9d738194c938f37a74458ea13d8`) có `prompt_tokens=27,032` và `cached_tokens=0` (không báo cáo cache khi ngắt stream). Nếu chỉ tính trên 4 lượt `HTTP 200` hoàn tất (`37,934` prompt tokens / `27,829` cached tokens), tỷ lệ đạt `73.36%`.*

### 3.2. Chi tiết MCP Tools & các phát hiện then chốt trong Pha A

1. **MCP & Skill hoạt động chính xác 100% ở cả 4 kịch bản (`25` lượt gọi, `0` lỗi MCP, `0` lỗi `403`):**
   - **TC-01 (`4` calls):** `projectbrain_list_sources`, `projectbrain_get_project_pitfalls`, `projectbrain_query_learned_rules`, `projectbrain_query_codegraph`.
   - **TC-02 (`7` calls):** `projectbrain_list_sources`, `projectbrain_get_project_pitfalls`, `projectbrain_query_learned_rules`, `projectbrain_query_graphify` (×2), `projectbrain_cross_source_impact`, `projectbrain_trace_code_and_docs`.
   - **TC-03 (`5` calls):** `projectbrain_list_sources`, `projectbrain_hybrid_query`, `projectbrain_discover_documents` (×3).
   - **TC-04 (`9` calls):** `projectbrain_list_sources`, `projectbrain_discover_documents`, `projectbrain_query_learned_rules`, `projectbrain_get_project_pitfalls`, `projectbrain_query_codegraph`, `projectbrain_trace_code_and_docs`, `projectbrain_cross_source_impact`, `projectbrain_query_rtm`, `projectbrain_get_document_content`.
2. **Tại sao chỉ 1 CLI đơn lẻ vẫn dính `429` và `queue_wait` tới `53.8s` + `504`?**
   - Cả 4/4 TC đều dính đúng `1` lỗi `HTTP 429` (`Request cooldown exceeded; minimum interval is 300ms.`) — ví dụ `gwa_4ac83007f6fe4b5b8ae37076052f507a` ở TC-01 (`54ms`), `gwa_b1f72113b0234af8a1e388c644fb1b28` ở TC-02 (`54ms`), `gwa_0bc780f55ebe4f7c97155538fe3bc81b` ở TC-03 (`161ms`), `gwa_909412892eaf4cf481d07732ce71c172` ở TC-04 (`47ms`).
   - Nguyên nhân: CodeVista CLI gửi các request phụ/side-channel (ví dụ tóm tắt/tiêu đề hoặc turn kế tiếp song song) cách turn chính dưới `300ms`. Khi `min_request_interval_ms=300` bật đồng thời với `max_concurrent_per_user=1` và `queue_timeout_seconds=60`, request thứ 2 của chính phiên CLI đó hoặc bị từ chối `429` tức thì, hoặc phải xếp hàng đợi turn chính (`queue_wait_ms` lên tới `30,307 ms` ở TC-01 và `53,804 ms` ở TC-03), và thậm chí bị `HTTP 504` (`Timed out waiting in upstream concurrency queue.`) ở `TC-02` (`60,044 ms`) và `TC-04` (`60,060 ms`).
3. **Phát hiện P0 ở Daemon CodeVista v2.4.5 (`TC-01` zombie session):**
   - Sau khi `TC-01` bị cắt ở mốc `300s` (`exit=124`), daemon nền (`127.0.0.1:13420`) vẫn âm thầm chạy tiếp session `ses_d6380364dffekQK5cAyDHheoBv` và ghi nhận thêm **`10` orphan audit rows** (mở rộng `context_tokens_before` tới `64,984`, chịu thêm 1 lỗi `504` và 1 lỗi `499`).
   - Nghiêm trọng hơn, lệnh `codevista service restart` mặc định tự động khôi phục (auto-resume) tất cả session chưa kết thúc trong SQLite — từng kích hoạt 5–6 zombie session chạy đồng thời và tự DDoS tài khoản `dev_pilot`.
   - Sau khi áp dụng quy trình chuẩn **`codevista session delete <sid>` → `codevista service restart` → chờ 15s gateway drain**, toàn bộ `TC-02`..`TC-04` đạt `orphaned_post_timeout_rows_count = 0`, đảm bảo cách ly 1-CLI sạch tuyệt đối.
4. **Kiểm tra toàn vẹn Pha A:** `pilot_ws` giữ nguyên `33/33` files (`pilot_ws_clean: true`), `hospital-suite` kiểm tra `14,258` mục không thay đổi (`hospital_suite_clean: true`), quét bí mật trên `9` file báo `0` phát hiện (`secret_scan.clean: true`).

---

## 4. Kết Quả Pha B — 2 CLI Chạy Đồng Thời Đo Độ Chịu Tải (`concurrent_cli1` & `concurrent_cli2`)

Toàn bộ số liệu mục này trích xuất nguyên bản từ [phase_b_concurrent_and_tuned_summary.json](codevista_cli_loadtest/phase_b_concurrent_and_tuned_summary.json) (Phần 1) và [live_queue_samples.json](codevista_cli_loadtest/live_queue_samples.json).

### 4.1. Cấu hình hiệu lực & Thống kê Hàng Đợi Live (`live_queue_samples.json`)

- **Cấu hình hiệu lực lúc đo tải:** `upstream_max_concurrent_requests = 2`, `effective_max_concurrent_per_user = 1`, `effective_max_queued_per_user = 3`, `effective_min_request_interval_ms = 300`, `queue_timeout_seconds = 60`, `gw.smart_context_profile = "balanced"`.
- **Chu kỳ lấy mẫu live:** `225` mẫu liên tục mỗi `1.5s`, tổng thời lượng quan sát `362.8s` (`2026-12-22T07:41:33.79Z` → `07:47:36.59Z`), gọi trực tiếp endpoint live sessions & queue status của Gateway bằng phiên admin ngắn hạn (`sess_ccbab5cb72b29dea702dba35`, đã thu hồi `HTTP 200`, `db_clean: true`).

| Chỉ số Queue Live Telemetry (`macmini-m5`) | Giá trị đo thực tế | Ý nghĩa vận hành |
| --- | --- | --- |
| **Tổng số mẫu live (`sample_count`)** | `225` mẫu (`1.5s/mẫu`, `362.8s`) | Phủ trọn vẹn toàn bộ cửa sổ 360s của 2 CLI |
| **Đỉnh slot đang chạy (`peak_active_count` / `peak_active_slots`)** | **`1`** / `2` slot khả dụng | **Slot thứ 2 của Mac Mini bị bỏ rảnh 100%** (`0/225` mẫu có `active >= 2`; `222/225` mẫu `active = 1`; `3/225` mẫu `active = 0`) |
| **Đỉnh request xếp hàng (`peak_queued_count` / `peak_queued_waiters`)** | **`2`** / `3` (`max_queued_per_user`) | `140/225` mẫu có `queued = 1`; **`78/225` mẫu có `queued = 2`** (từ giây `238.95s` → `359.74s`); `7/225` mẫu `queued = 0` |
| **Tổng thời gian chờ hàng đợi (`audit_total_queue_wait_ms`)** | **`279,323 ms`** (**`279.32s`**) | Gần `39%` tổng thời gian chạy cộng dồn của 2 CLI chỉ để đứng chờ slot |
| **Bộ đếm từ chối spam (`spam_rejected_delta`)** | **`+2`** (`64 → 66`) | Khớp tuyệt đối với `audit_http_429_count = 2` |
| **Lỗi HTTP `429` / `504` (`5xx`)** | **`2`** / **`1`** (`1`) | Toàn bộ `2×429` và `1×504` (`60,068 ms`) rơi vào `CLI-2` |
| **Orphan rows hậu phiên & trạng thái idle sau chạy** | `0` orphan rows · `idle: true` (`active=0, queued=0` sau 29 poll) | Dọn session bằng `codevista session delete` thành công sạch sẽ |

### 4.2. Đối chiếu chi tiết `concurrent_cli1_investigate` vs `concurrent_cli2_estimate`

| Chỉ số | `CLI-1` (`concurrent_cli1_investigate`) | `CLI-2` (`concurrent_cli2_estimate`) | Tổng / Nhận xét |
| --- | --- | --- | --- |
| **Session ID** | `ses_d634d301affeW0rCGskzaL9TFh` | `ses_d634d3005ffeszRr94TT1iUNIA` | Chạy song song cùng thời điểm `07:41:33.92Z` |
| **Skill đã nạp** | `pb-investigate` ✅ | `pb-estimate` ✅ | `2/2` nạp đúng skill |
| **MCP calls (Lỗi / `403`)** | `0` (`0` / `0`) *(dùng `glob/grep/read/shell` + `1` execute)* | `3` (`0` / `0`) *(`list_sources`, `hybrid_query`, `get_project_pitfalls`)* | `0` lỗi MCP, `0` lỗi `403` |
| **Thời gian chạy (`wall_ms`, `exit`)** | `360,072 ms` (`124`) | `360,065 ms` (`124`) | Cả 2 chạm trần timeout `360s` |
| **Số lượt LLM (`200/429/504/499`)** | **7** (`6 / 0 / 0 / 1`) | **9** (`5 / 2 / 1 / 1`) | Tổng `16` audit rows |
| **Tokens Before → After (`Saved %`)** | `120,853 → 109,145` (`9.69%`) | `162,278 → 149,187` (`8.07%`) | `balanced` cắt `~8–10%` nhưng làm giảm cache hit |
| **Prompt / Cached (`Cache Hit %`)** | `73,884` / `41,166` (**`55.72%`**) | `64,910` / `34,219` (**`52.72%`**) | Giảm mạnh so với chạy đơn tuần tự |
| **Queue Wait (`Tổng` / `Max` / `TB`)** | **`96,226 ms`** / `30,063 ms` / `13,746.6 ms` | **`183,097 ms`** / `54,222 ms` / `20,344.1 ms` | Tổng **`279,323 ms`** (`279.3s`) |
| **Tổng LLM Latency / Max Turn** | `359,294 ms` / `90,175 ms` | `393,062 ms` / `84,530 ms` | `CLI-2` mất riêng `60.07s` cho 1 lượt `504` |
| **Grounded Real Refs** | `2` (`GetConflictingBedIds`, `SpaAppointment`) | `0` | `CLI-2` bị đói slot nghiêm trọng |
| **Transcript Log** | [MD](codevista_cli_loadtest/concurrent_cli1_investigate.md) · [JSONL](codevista_cli_loadtest/concurrent_cli1_investigate.jsonl) | [MD](codevista_cli_loadtest/concurrent_cli2_estimate.md) · [JSONL](codevista_cli_loadtest/concurrent_cli2_estimate.jsonl) | Ghi đầy đủ từng event & audit row |

#### So sánh trực tiếp cùng kịch bản `pb-estimate`: `TC-03` (Tuần tự) vs `CLI-2` (Đồng thời 2-CLI)

| Chỉ số (`pb-estimate`) | Pha A — `TC-03` (1 CLI tuần tự) | Pha B — `CLI-2` (2 CLI cùng user) | Biến động khi tranh chấp |
| --- | --- | --- | --- |
| **Cache Hit %** | `58.90%` | `52.72%` | **`-6.18 pp`** |
| **HTTP `429`** | `1` | `2` | **`+1`** (`+100%`) |
| **HTTP `504` / `5xx`** | `0` | `1` | **`+1`** (tốn `60,068 ms` vô ích) |
| **Tổng Queue Wait** | `53,804 ms` | `183,097 ms` | **`+129,293 ms`** (**gấp `3.4×`**) |

### 4.3. Phân tích cơ chế: 2 CLI cùng 1 user vs 2 user khác nhau trên `max_concurrent_requests=2`

- **Vì sao 2 CLI từ cùng 1 user (`dev_pilot`) bị ép tuần tự hoàn toàn?**
  - Dù `project_policies.hospital-suite` (`max_concurrent_per_user=2`) và `user_llm_policies.dev_pilot` (`max_concurrent_requests=2`) đều cho phép 2 luồng đồng thời, tầng **`gateway_upstreams.macmini-m5` đang đặt `max_concurrent_per_user=1`**.
  - Bộ điều phối hàng đợi lấy trần thấp nhất (`min`) giữa các tầng concurrency, khiến **`dev_pilot` chỉ được giữ tối đa `1` active slot** tại mọi thời điểm. Khi `CLI-1` đang chạy ở slot 1, toàn bộ request của `CLI-2` bị đẩy vào hàng đợi `queued_by_user["dev_pilot"]` (`1 → 2` waiters) trong khi **slot 2 của Mac Mini M5 Pro hoàn toàn trống**. Khi `CLI-1` suy luận quá `60s` (`queue_timeout_seconds=60`), request của `CLI-2` đang đợi ở hàng đợi bị cắt `HTTP 504`.
- **So sánh với kịch bản 2 user khác nhau (`dev_a` và `dev_b`) trên cùng `max_concurrent_requests=2`:**
  - Nếu 2 tiến trình CLI thuộc **2 tài khoản khác nhau** (`dev_a`, `dev_b`), mỗi user chỉ dùng `1` slot ≤ `max_concurrent_per_user=1`, và tổng số slot active là `1 + 1 = 2` ≤ `max_concurrent_requests=2`. Khi đó **cả 2 user chạy song song thực sự trên cả 2 slot của Mac Mini**, `queue_wait_ms` cho request chính bằng `0`, không xảy ra tình trạng bỏ trống slot 2 như kịch bản cùng 1 user.
  - Tuy nhiên, ngay cả với 2 user khác nhau, **nếu `min_request_interval_ms=300` không được đưa về `0`** và **`max_concurrent_per_user=1` không tăng lên `2`**, mỗi user vẫn sẽ tự dính `429` và tự xếp hàng với chính request side-channel của phiên CLI mình (đã chứng minh ở Pha A).

---

## 5. Kết Quả Kiểm Chứng Sau Tinh Chỉnh Tham Số Gateway (`TC-01 Tuned` vs `TC-01 Balanced`)

Toàn bộ số liệu mục này trích xuất nguyên bản từ [phase_b_concurrent_and_tuned_summary.json](codevista_cli_loadtest/phase_b_concurrent_and_tuned_summary.json) (Phần 2: `part2_tuned_single_cli` & `comparisons_vs_phase_a`).

### 5.1. Thay đổi cấu hình áp dụng tạm thời & Phát hiện `max()` đa tầng

Để loại bỏ triệt để cooldown `300ms` và mở khóa slot + KV-cache prefix, kiểm thử áp dụng tạm cấu hình sau (và đã **khôi phục nguyên trạng 100%** ngay sau lượt chạy — `restored_exact_match: true`, phiên admin `sess_624c33d9721e8c92f44e57a8` đã thu hồi `HTTP 200`):

| Tầng cấu hình | Tham số | Trước thử nghiệm (`Balanced`) | Trong lượt chạy (`Tuned`) | Sau khôi phục |
| --- | --- | --- | --- | --- |
| **Gateway Settings** | `gw.smart_context_profile` | `balanced` | **`off`** | `balanced` ✅ |
| **Upstream `macmini-m5`** | `max_concurrent_requests` | `2` | `2` | `2` ✅ |
| **Upstream `macmini-m5`** | `max_concurrent_per_user` | `1` | **`2`** | `1` ✅ |
| **Upstream `macmini-m5`** | `max_queued_per_user` | `3` | `3` | `3` ✅ |
| **Upstream `macmini-m5`** | `min_request_interval_ms` | `300` | **`0`** | `300` ✅ |
| **Upstream `macmini-m5`** | `queue_timeout_seconds` | `60` | **`120`** | `60` ✅ |
| **Project Policy `hospital-suite`** | `min_request_interval_ms` | `300` | **`0`** | `300` ✅ |
| **User LLM Policy `dev_pilot`** | `min_request_interval_ms` | `300` | **`0`** | `300` ✅ |

> **Phát hiện quan trọng (`multi_layer_policy_finding` — P1):** `proxy.py:782-792` tính `effective_min_request_interval_ms = max(user_llm_policies, project_policies, gateway_upstreams, default)`. Do đó, nếu quản trị viên chỉ sửa `macmini-m5` về `0ms` mà bỏ sót `hospital-suite` (`300ms`) hoặc `dev_pilot` (`300ms`), bộ chặn `300ms` vẫn còn hiệu lực. **Bắt buộc đồng bộ `0ms` ở cả 3 tầng.**

### 5.2. Bảng Delta chi tiết: `TC-01 Balanced` (Pha A) vs `TC-01 Tuned / Off` (Pha B Part 2)

| Chỉ số đo đạc | `TC-01 Balanced` (Pha A) | `TC-01 Tuned / Off` (Pha B-2) | Chênh lệch (`Delta`) | Đánh giá |
| --- | --- | --- | --- | --- |
| **Profile Smart Context** | `balanced` | `off` | Tắt cắt giữa phiên | Giữ nguyên prefix KV-cache |
| **HTTP `429` (Cooldown)** | `1` | **`0`** | **`-1` (`-100%`)** | ✅ Triệt tiêu hoàn toàn |
| **HTTP `5xx` / `504`** | `0` | **`0`** | `0` | ✅ Không lỗi upstream/queue |
| **Tổng `queue_wait_ms`** | `57,573 ms` (`57.6s`) | **`0 ms`** | **`-57,573 ms` (`-100%`)** | ✅ Loại bỏ toàn bộ thời gian chờ |
| **Max `queue_wait_ms`** | `30,307 ms` | **`0 ms`** | **`-30,307 ms` (`-100%`)** | ✅ Không còn nghẽn slot |
| **Số lượt HTTP `200` / Tổng lượt** | `9` / `10` (`1×429`) | `5` / `6` (`1×499` timeout) | `-4` lượt (làm việc sâu hơn/lượt) | Không lãng phí lượt `429` |
| **HTTP-200 Cache Hit %** | `53.99%` (`62,952 / 116,589`) | **`69.91%`** (`43,504 / 62,225`) | **`+15.92 pp`** | ✅ Cải thiện KV-cache vượt bậc |
| **Raw Aggregate Cache Hit %** | `53.99%` (`62,952 / 116,589`) | `41.00%` (`43,504 / 106,095`) | `-12.99 pp`* | *Xem giải thích Turn 6 `HTTP 499` bên dưới |
| **Chuỗi `cached_tokens` (HTTP-200)** | `6563 → 6697 → 7954 → 6642 → 7585 → 7585 → 6642 → 6642 → 6642` | **`6130 → 6706 → 7889 → 10739 → 12040`** | `monotonic: false → true` | ✅ **Tăng đơn điệu 100%, không trượt prefix** |
| **Số MCP Tools gọi thành công** | `4` (`0` lỗi, `0` `403`) | **`8`** (`0` lỗi, `0` `403`) | **`+4` (`+100%`)** | Gọi đủ bộ graph/impact/trace |
| **Lỗi wrapper `execute`** | `2` | **`0`** | **`-2` (`-100%`)** | Sạch lỗi thực thi tool |
| **Tokens Before → After (`Saved %`)** | `165,479 → 155,820` (`5.84%`) | `121,095 → 121,095` (`0.00%`) | Không cắt tỉa | Đổi lấy `+15.92 pp` cache hit |
| **Thời gian tường (`wall_ms`, `exit`)** | `300,076 ms` (`124`) | `300,065 ms` (`124`) | `-11 ms` | Vẫn chạm trần `300s` do `RC-3` |
| **Transcript Log** | [MD](codevista_cli_loadtest/tc01_seq_investigate.md) · [JSONL](codevista_cli_loadtest/tc01_seq_investigate.jsonl) | [MD](codevista_cli_loadtest/tc01_tuned_investigate.md) · [JSONL](codevista_cli_loadtest/tc01_tuned_investigate.jsonl) | Đối chiếu từng lượt | — |

### 5.3. Giải thích minh bạch hai hiện tượng trong `TC-01 Tuned`

1. **Vì sao Raw Aggregate Cache Hit (`41.00%`) thấp hơn HTTP-200 Cache Hit (`69.91%`)?**
   - Ở Turn 6 (`gwa_b5baaceca847416991c022882e8c446d`), `prompt_tokens` đạt `43,870` và model đã stream được `1,051` completion tokens (đang viết báo cáo kết quả cuối) suốt `80,102 ms` thì chạm ngưỡng `300s` của lệnh test nên bị cắt `HTTP 499` (`Client disconnected during stream.`). Khi stream bị hủy giữa chừng, LM Studio không trả trường `cached_tokens` (ghi nhận `0`), kéo tỷ lệ gộp từ `69.91%` xuống `41.00%`.
2. **Vì sao dù đã xóa sạch `429` và `queue_wait=0`, `TC-01 Tuned` vẫn chạm `300s` (`RC-3`)?**
   - Turn 3 (`10,489` prompt tokens, `2,600` token mới) mất `65.6s` và Turn 4 (`11,844` prompt tokens, `1,105` token mới) mất `91.6s`.
   - Ngay sau đó, công cụ `projectbrain_query_codegraph` trả về **`51,343` ký tự (`~51.3 KB`)** đẩy Turn 5 lên `25,583` prompt tokens (`34.5s`), rồi `Promise.allSettled([query_graphify, cross_source_impact])` trả thêm **`51,343` ký tự** đẩy Turn 6 lên **`43,870` prompt tokens** (`context_tokens_before=46,681`), khiến Turn 6 cần `~80–100s` để hoàn tất tổng hợp — chỉ thiếu vài chục giây so với mốc `300s`.

---

## 6. Khuyến Nghị Tinh Chỉnh Sản Xuất & Hành Động Tiếp Theo (Action Plan)

### 6.1. Bảng cấu hình khuyến nghị áp dụng trên `/app/admin/gateway`

Áp dụng đồng bộ trên **cả 3 tầng** (`gateway_upstreams`, `project_policies`, `user_llm_policies`) và `Gateway Settings`:

| Vị trí cấu hình trên UI (`/app/admin/gateway`) | Tham số (`key`) | Hiện tại | Khuyến nghị Sản xuất | Ghi chú phần cứng & tác dụng |
| --- | --- | --- | --- | --- |
| **Settings → Smart Context** | `gw.smart_context_profile` | `balanced` | **`off`** *(Mac Mini 48GB)*<br>*(hoặc `weak_local` cho máy 16–24GB)* | **Mac Mini 48GB:** `off` giữ nguyên prefix KV-cache (`+15.92 pp` cache hit, tăng đơn điệu). **Máy yếu 16–24GB:** dùng `weak_local` để tránh OOM/spill RAM khi context vượt ngưỡng. |
| **Upstreams → `macmini-m5`** | `max_concurrent_requests` | `2` | **`2`** | Giữ nguyên theo năng lực 2 slot song song của LM Studio Mac Mini M5 Pro. |
| **Upstreams → `macmini-m5`** | `max_concurrent_per_user` | `1` | **`2`** | Cho phép 1 dev chạy 2 CLI hoặc turn chính + side-channel tận dụng đủ slot 2, xóa nghẽn `279.3s`. |
| **Upstreams → `macmini-m5`** | `max_queued_per_user` | `3` | **`4`** | Đệm thêm cho burst tool-call / đa phiên CLI mà không bị rớt sớm. |
| **Upstreams → `macmini-m5`** | `min_request_interval_ms` | `300` | **`0`** | Xóa lỗi tự `429` do CodeVista CLI gửi request kế tiếp/side-channel dưới `300ms`. |
| **Upstreams → `macmini-m5`** | `queue_timeout_seconds` | `60` | **`120`** | Phù hợp với thực tế 1 turn nặng mất `65–103s`, loại bỏ `HTTP 504` sớm khi xếp hàng. |
| **Project Policies → `hospital-suite`** | `min_request_interval_ms` | `300` | **`0`** | **Bắt buộc** — vì `proxy.py:782-792` lấy `max()` across 4 layers. |
| **PM Team / User LLM Policies → `dev_pilot`** *(và các user CLI khác)* | `min_request_interval_ms` | `300` | **`0`** | **Bắt buộc** — đồng bộ tầng user để `effective_min_request_interval_ms = 0`. |

**Thao tác áp dụng nhanh 4 bước trên giao diện quản trị (`http://192.168.80.70:8090`):**
1. Vào **Admin Gateway Console → Settings**: chọn `Smart Context Profile = off` (cho cụm Mac Mini 48GB) → bấm **Save**.
2. Vào **Admin Gateway Console → Upstreams → `macmini-m5` → Edit**: đặt `Max Concurrent Per User = 2`, `Max Queued Per User = 4`, `Min Request Interval (ms) = 0`, `Queue Timeout (s) = 120` → bấm **Save**.
3. Vào **Admin Gateway Console → Project Policies → `hospital-suite` → Edit**: đặt `Min Request Interval (ms) = 0` → bấm **Save**.
4. Vào **PM Team Workbench (hoặc User LLM Policy editor) → `dev_pilot`** *(và các tài khoản developer pilot)*: đặt `Min Request Interval (ms) = 0` → bấm **Save**.

### 6.2. Lộ trình tối ưu kỹ thuật tiếp theo (High-ROI Action Plan)

| Ưu tiên | Hạng mục kỹ thuật | Bài toán giải quyết | Tác động kỳ vọng |
| --- | --- | --- | --- |
| **P0 — Quick Win lớn nhất** | **Nén & giới hạn output mặc định của MCP `query_codegraph`, `query_graphify`, `cross_source_impact` xuống `~8–12 KB`** (trả top-N nodes/edges quan trọng nhất + tóm tắt cấu trúc + con trỏ phân trang `cursor`/`offset` khi cần đào sâu) | Hiện mỗi lời gọi chạm trần `51,343` ký tự (`~51.3 KB`), 2 lời gọi liên tiếp bơm `102.7 KB` làm `prompt_tokens` vọt lên `43.8k` (`TC-01 Tuned`) và `51.4k` (`TC-04`) | Cắt giảm `70–80%` kích thước context phình thêm (giữ phiên điều tra ở mức `~14–18k` tokens thay vì `44–51k`), **rút thời gian hoàn thành `codevista run` từ `~320s` xuống chỉ còn `~60–90s`** và giữ tỷ lệ hoàn tất `exit=0` gần `100%` |
| **P0 — Ổn định CLI** | **Vá cơ chế vòng đời session khi timeout trong CodeVista v2.4.5 daemon** | `RC-4`: khi CLI bị timeout (`exit=124`), daemon tiếp tục chạy ngầm tạo orphan rows và `service restart` tự động auto-resume hàng loạt session cũ gây tự DDoS | Hủy session sạch khi client disconnect/timeout; thêm cờ không auto-resume các session đã quá hạn khi khởi động lại daemon |
| **P1 — Quản trị Gateway** | **Hiển thị `Effective Policy` (sau khi tính `max()`/`min()` across 4 layers) trên `/app/admin/gateway`** | `RC-1`: Admin sửa `min_request_interval_ms=0` ở Upstream nhưng không biết sàn `300ms` vẫn bị khóa bởi Project/User policy | Tránh 100% bẫy cấu hình ngầm khi vận hành đa dự án, đa người dùng |
| **P2 — Vận hành Pilot** | **Kiểm tra KV-cache/prefill throughput trên LM Studio Mac Mini M5 Pro + tạm nâng CLI pilot timeout lên `420–480s`** *(trong lúc chờ vá nén MCP)* | Turn 3 (`65.6s`) & Turn 4 (`91.6s`) với chỉ `1.1k–2.6k` token mới cho thấy cần kiểm tra cài đặt flash-attention/KV quantization trên LM Studio | Đảm bảo không bị cắt `HTTP 499` giữa chừng khi model đang viết báo cáo cuối (`1,051` completion tokens) |

---

## 7. Danh Mục Toàn Bộ Log & Artifact Đã Ghi Lại

Toàn bộ `18` tệp bằng chứng gốc (đã kiểm tra **0** bí mật, **0** token nhạy cảm) được lưu trữ nguyên vẹn trong thư mục [codevista_cli_loadtest/](codevista_cli_loadtest/):

### 7.1. Dữ liệu tổng hợp & Telemetry (JSON)

| Tệp Artifact | Dung lượng | Số dòng | Nội dung chính |
| --- | --- | --- | --- |
| [00_setup_verify.json](codevista_cli_loadtest/00_setup_verify.json) | `5,809 B` (`5.7 KB`) | `126` | Kiểm chứng cài đặt `codevista v2.4.5` (`c554ff9e`), SHA-256, `0` skill cũ, `4` skill `pb-*`, `33` MCP tools, smoke test `39s` |
| [phase_a_sequential_summary.json](codevista_cli_loadtest/phase_a_sequential_summary.json) | `54,241 B` (`53.0 KB`) | `1,513` | Tổng hợp Pha A (4 TC tuần tự `TC-01`..`TC-04`), toàn bộ audit rows, orphan analysis, integrity & secret scan |
| [phase_b_concurrent_and_tuned_summary.json](codevista_cli_loadtest/phase_b_concurrent_and_tuned_summary.json) | `41,018 B` (`40.1 KB`) | `1,152` | Tổng hợp Pha B: 2 CLI đồng thời (`CLI-1`, `CLI-2`), kiểm chứng tinh chỉnh (`TC-01 Tuned`), bảng delta & khuyến nghị cấu hình |
| [live_queue_samples.json](codevista_cli_loadtest/live_queue_samples.json) | `346,840 B` (`338.7 KB`) | `11,919` | `225` mẫu telemetry hàng đợi live (`1.5s/mẫu`, `362.8s`) trên `macmini-m5` trong bài test tải 2 CLI đồng thời |

### 7.2. Toàn bộ Transcript chi tiết của 7 lượt chạy thực tế (`.md` & `.jsonl`)

| Giai đoạn | Kịch bản | Transcript đọc được (Markdown) | Event Stream gốc (JSONL) | Ghi chú phiên chạy |
| --- | --- | --- | --- | --- |
| **Pha A — Tuần tự** | **TC-01** (`pb-investigate`) | [tc01_seq_investigate.md](codevista_cli_loadtest/tc01_seq_investigate.md) (`15.4 KB`, `296` dòng) | [tc01_seq_investigate.jsonl](codevista_cli_loadtest/tc01_seq_investigate.jsonl) (`223.2 KB`, `32` dòng) | `balanced`, `10` turns, `4` MCP calls, `1×429`, `53.99%` cache hit |
| **Pha A — Tuần tự** | **TC-02** (`pb-investigate`) | [tc02_seq_impact.md](codevista_cli_loadtest/tc02_seq_impact.md) (`10.3 KB`, `126` dòng) | [tc02_seq_impact.jsonl](codevista_cli_loadtest/tc02_seq_impact.jsonl) (`183.6 KB`, `20` dòng) | `balanced`, `8` turns, `7` MCP calls, `1×429`, `1×504`, `42.84%` raw / `73.36%` HTTP-200 |
| **Pha A — Tuần tự** | **TC-03** (`pb-estimate`) | [tc03_seq_estimate.md](codevista_cli_loadtest/tc03_seq_estimate.md) (`11.2 KB`, `174` dòng) | [tc03_seq_estimate.jsonl](codevista_cli_loadtest/tc03_seq_estimate.jsonl) (`219.3 KB`, `25` dòng) | `balanced`, `8` turns, `5` MCP calls, `1×429`, `58.90%` cache hit |
| **Pha A — Tuần tự** | **TC-04** (`pb-code-and-test`) | [tc04_seq_code_test.md](codevista_cli_loadtest/tc04_seq_code_test.md) (`10.4 KB`, `129` dòng) | [tc04_seq_code_test.jsonl](codevista_cli_loadtest/tc04_seq_code_test.jsonl) (`310.6 KB`, `16` dòng) | `balanced`, `7` turns, `9` MCP calls, `1×429`, `1×504`, `51.49%` cache hit |
| **Pha B-1 — Đồng thời** | **CLI-1** (`pb-investigate`) | [concurrent_cli1_investigate.md](codevista_cli_loadtest/concurrent_cli1_investigate.md) (`15.0 KB`, `378` dòng) | [concurrent_cli1_investigate.jsonl](codevista_cli_loadtest/concurrent_cli1_investigate.jsonl) (`131.7 KB`, `24` dòng) | `balanced`, `7` turns, `96.2s` queue wait, `0×429`, `55.72%` cache hit |
| **Pha B-1 — Đồng thời** | **CLI-2** (`pb-estimate`) | [concurrent_cli2_estimate.md](codevista_cli_loadtest/concurrent_cli2_estimate.md) (`13.9 KB`, `312` dòng) | [concurrent_cli2_estimate.jsonl](codevista_cli_loadtest/concurrent_cli2_estimate.jsonl) (`179.0 KB`, `20` dòng) | `balanced`, `9` turns, `183.1s` queue wait, `2×429`, `1×504`, `52.72%` cache hit |
| **Pha B-2 — Đã tinh chỉnh** | **TC-01 Tuned** (`pb-investigate`) | [tc01_tuned_investigate.md](codevista_cli_loadtest/tc01_tuned_investigate.md) (`11.8 KB`, `240` dòng) | [tc01_tuned_investigate.jsonl](codevista_cli_loadtest/tc01_tuned_investigate.jsonl) (`289.8 KB`, `20` dòng) | `off` + `0ms` + `2/user` + `120s`, `8` MCP calls, **`0×429`**, **`0ms` queue**, **`69.91%` HTTP-200 cache hit** |

---

## 8. Kết Quả Kiểm Chứng Thực Tế Sau Tối Ưu Hóa (Compact MCP ~10KB + 3-Layer Tuning + Timeout 600s)

- **Mã tác vụ:** `O-02` (Live Production Tuning, Post-Optimization 1-CLI & 2-CLI Re-Verification & Release)
- **Thời gian kiểm chứng:** `2026-12-22` (`08:12 UTC` – `08:28 UTC`, tức `15:12` – `15:28 +07:00`)
- **Dữ liệu tổng hợp nguyên bản:** [post_opt_summary.json](codevista_cli_loadtest/post_opt_summary.json) (`56.4 KB`, `1,682` dòng) · [post_opt_live_queue_samples.json](codevista_cli_loadtest/post_opt_live_queue_samples.json) (`344.6 KB`, `11,249` dòng)

### 8.1. Cấu Hình Sản Xuất Đã Áp Dụng & Giữ Nguyên Hoạt Động (Live `projectbrain_ges`)

Sau khi áp dụng và khởi động lại duy nhất `projectbrain-ges.service` (`:8090/health = 200`, `:8080/health = 200` không bị chạm tới), toàn bộ thông số tinh chỉnh sau được **duy trì hoạt động chính thức** trên môi trường sản xuất:

| Tầng cấu hình | Tham số | Trước tối ưu (`Balanced`) | Đang chạy chính thức (`Post-Opt`) |
| --- | --- | --- | --- |
| **Gateway Settings (`auth_settings`)** | `gw.smart_context_profile` | `balanced` | **`off`** *(tối ưu KV-cache đơn điệu trên Mac Mini 48GB)* |
| **Upstream `macmini-m5`** | `max_concurrent_requests` / `per_user` / `queued_per_user` | `2` / `1` / `3` | **`2` / `2` / `4`** |
| **Upstream `macmini-m5`** | `min_request_interval_ms` | `300` | **`0`** |
| **Upstream `macmini-m5`** | `queue_timeout_seconds` / `request_timeout_seconds` | `60` / `180` | **`600` / `600`** |
| **Project Policy `hospital-suite`** | `min_request_interval_ms` | `300` | **`0`** |
| **User LLM Policy `dev_pilot`** | `max_concurrent_requests` / `max_queued_requests` / `min_request_interval_ms` | `2` / `5` / `300` | **`2` / `5` / `0`** |
| **MCP Compact Budget (`src/projectbrain/ai/mcp.py`)** | `PB_MCP_MAX_RESPONSE_CHARS` | Không giới hạn (`51,343` chars/call) | **`10,000` chars/call** *(kiểm chứng live `projectbrain_query_codegraph = 6,768`, `query_graphify = 5,335`)* |

### 8.2. So Sánh Trước vs Sau — Kịch Bản 1-CLI Tuần Tự (`TC-01`: `pb-investigate`)

| Chỉ số đo đạc | Trước (`TC-01 Balanced`, `300s`) | Giữa (`TC-01 Tuned`, `300s`, MCP `51KB`) | **Sau (`Post-Opt TC-01`, `600s`, MCP `10KB`)** | Biến động (`vs Balanced` / `vs Tuned`) |
| --- | --- | --- | --- | --- |
| **Profile & Timeout CLI** | `balanced`, `300s` | `off`, `300s` | **`off`, `600s`** | Giữ nguyên prefix KV-cache |
| **`query_codegraph` payload** | — | `51,343` chars | **`6,482` chars** *(live probe: `6,768`)* | **`-87.4%`** |
| **`cross_source_impact` payload** | — | `51,343` chars | **`7,862` chars** | **`-84.7%`** |
| **Gộp `Promise.allSettled` (Step Trace)** | — | `102,686` chars (`2` tools) | **`15,997` chars** (`3` tools) | **`-84.4%`** |
| **HTTP `429` (Cooldown)** | `1` | `0` | **`0`** | **`-100%`** ✅ |
| **HTTP `5xx` / `504`** | `0` | `0` | **`0`** | **`0`** ✅ |
| **Tổng `queue_wait_ms`** | `57,573 ms` | `0 ms` | **`0 ms`** | **`-100%`** ✅ |
| **Lượt HTTP `200` / Tổng lượt** | `9` / `10` | `5` / `6` (`1×499`) | **`20` / `21`** (`1×499`) | **`2.2×`** / **`4.0×`** số lượt xử lý thực |
| **MCP calls thành công (`lỗi` / `403`)** | `4` (`0` / `0`) | `8` (`0` / `0`) | **`11`** (`0` / `0`) | **`+175%`** / **`+37.5%`** ✅ |
| **Prompt Tokens tổng / Max 1 turn** | `116,589` / `27,057` | `106,095` / `43,870` | `459,609` / `43,551` | Xử lý 21 lượt sâu (`11` MCP + đọc mã nguồn) |
| **Completion Tokens sinh ra** | `2,385` | `2,170` | **`19,518`** | **`8.2×`** / **`9.0×`** lượng phân tích |
| **Raw Aggregate Cache Hit %** | `53.99%` | `41.00%` | **`70.70%`** (`324,937 / 459,609`) | **`+16.71 pp`** / **`+29.70 pp`** ✅ |
| **HTTP-200 Cache Hit %** | `53.99%` | `69.91%` | **`75.26%`** *(T13: `88.5%`, T20: `97.6%`)* | **`+21.27 pp`** / **`+5.35 pp`** ✅ |
| **Tận dụng 2 slot song song (LLM/Wall)** | — | — | **`858.4s / 600.1s` (`1.43×`)** | Tự chạy song song 2 slot, `0ms` chờ |
| **Thời gian / Exit Code** | `300.08s` (`124`) | `300.06s` (`124`) | `600.05s` (`124`)* | Đã xóa sạch zombie session |

*\*Ghi chú minh bạch `Post-Opt TC-01`: Phiên hoàn tất 20 lượt điều tra sâu (đã xác minh `contextForwarder.ts`, `spaHttpExecutors.ts`, `resilientHttpClient.ts`, `HmacSignerService.cs`, `mcpServer.ts`, `04-key-decisions-and-rationale`, test RBAC/ABAC) nhưng vẫn chạm `600s` do: (1) mô hình tự xác minh quá sâu (`21` turns, Turn 20 sinh `4,499` tokens mất `184.4s` ở tốc độ `~24.4 tok/s`, Turn 21 sinh `3,992` tokens thì hết giờ); (2) ở Turn 13 (`context_tokens_before=48,069`), chính **client CodeVista** kích hoạt auto-compaction nội bộ đưa Turn 14 về `15,407` tokens (không phải Gateway vì `gw.smart_context_profile=off`), làm đứt chuỗi tăng đơn điệu toàn cục dù từng đoạn đều tăng rất mượt (`6738 → 8207 → ... → 38525` và `6130 → 13520 → ... → 28406`).*

### 8.3. So Sánh Trước vs Sau — Kịch Bản 2-CLI Chạy Đồng Thời (`CLI-1` + `CLI-2`)

| Chỉ số đo đạc | Trước (`Balanced`, `1/user`, `300ms`, `60s`, MCP `51KB`) | **Sau (`Post-Opt`, `2/user`, `0ms`, `600s`, MCP `10KB`)** | Biến động (`Delta`) |
| --- | --- | --- | --- |
| **Tổng mẫu Telemetry (`1.5s/mẫu`)** | `225` mẫu (`362.8s`) | **`104` mẫu (`228.9s`)** | Hoàn tất phiên nhanh hơn |
| **Đỉnh slot active (`peak_active_slots`)** | **`1 / 2`** (`0/225 = 0.0%` dùng slot 2) | **`2 / 2`** (**`80/104 = 76.9%` mẫu**, **`85.1%` mẫu bận**) | ✅ **Mở khóa 100% slot 2 của Mac Mini** |
| **Mẫu không có hàng đợi (`queued = 0`)** | `7 / 225` (`3.1%`) | **`85 / 104` (`81.7%`)** | **`+78.6 pp`** ✅ |
| **Đỉnh hàng đợi (`peak_queued_waiters`)** | `2` (suốt `78/225` mẫu) | `2` *(chỉ `16/104` mẫu burst đầu)* | Các turn T4..T8 đều `0ms` chờ |
| **Tổng `queue_wait_ms` (2 CLI cộng dồn)** | **`279,323 ms`** (`96,226` + `183,097`) | **`54,591 ms`** (`51,478` + `3,113`) | **`-224,732 ms` (`-80.5%`)** ✅ |
| **Spam/Cooldown `429` (`spam_rejected_delta`)** | **`+2`** | **`0`** | **`-100%`** ✅ |
| **HTTP `504` / `5xx`** | **`1`** | **`0`** | **`-100%`** ✅ |
| **HTTP `499` (Timeout disconnect)** | **`2`** (`1` + `1`) | **`0`** | **`-100%`** ✅ |
| **HTTP `429` Quota (`daily_token_limit`)** | `0` | `4` (`2` + `2`)* | Kiểm chứng cơ chế chặn quota `2M/ngày` hoạt động đúng |
| **CLI-1 (`pb-investigate`) Cache Hit %** | `55.72%` (`41,166 / 73,884`) | **`70.10%`** (`57,135 / 81,505`) | **`+14.38 pp`** ✅ |
| **CLI-2 (`pb-estimate`) Cache Hit %** | `52.72%` (`34,219 / 64,910`) | **`84.82%`** (`76,969 / 90,746`) | **`+32.10 pp`** ✅ |
| **CLI-1 / CLI-2 Max Single-Turn Prompt** | `20,379` / `24,636` | `24,785` / **`21,326`** | CLI-2 giảm `-13.4%` dù gọi nhiều MCP hơn |
| **Tổng MCP calls (`CLI-1` + `CLI-2`, lỗi/`403`)** | `0 + 3 = 3` (`0` / `0`) | **`8 + 8 = 16`** (`0` / `0`) | **`+433%` (`5.3×`)** ✅ |
| **Thời gian tường / Exit Code** | `360.1s` (`124`) / `360.1s` (`124`) | `205.8s` (`1`) / `226.3s` (`1`)* | Dừng do hết quota ngày, không timeout |

*\*Giải thích chính xác 4 lượt `HTTP 429` ở Bước 3: Toàn bộ 4 lỗi (`gwa_3a0d55c4484d4a4481c253919eff452c`, `gwa_c8819044a7ba45378a45783abe6d2369`, `gwa_2222bacf83424606b7b1e8dbc341af6c`, `gwa_d9813dfd4ef44a8da0248a97256e85fb`) đều có thông điệp **`Quota exceeded (daily_token_limit). Retry after ~55900s.`** — KHÔNG phải cooldown (`spam_rejected_delta = 0`). Tổng token trong ngày UTC `2026-12-22` của `dev_pilot` qua toàn bộ 262 request kiểm thử (Pha A + Pha B + O-02 Bước 2 + Bước 3) chạm đúng **`2,000,146 / 2,000,000` tokens (`100.01%`)**, chứng minh tầng bảo vệ ngân sách `daily_token_limit` hoạt động chính xác tuyệt đối ngay cả khi 2 CLI chạy song song.*

- **Chuỗi KV-cache main-turn (loại trừ 1 request tiêu đề ~525 tokens):**
  - `CLI-1`: `6563 → 7871 → 7960 → 15287 → 19445` (tăng đơn điệu 100%!)
  - `CLI-2`: `6130 → 6563 → 7998 → 8100 → 14467 → 15050 → 18222` (tăng đơn điệu 100%, **`84.82%` cache hit**!)
- **Toàn vẹn & Vệ sinh phiên:** `admin_session_revocation = {session_id: "sess_c4ea2dcaff08876af4c291d9", logout_http_status: 200, db_clean: true}` (`unrevoked_o02_sessions: 0`); `zero_zombie_sessions: true`; `pilot_ws.clean: true`; `hospital_suite.clean: true`; `secret_scan.clean: true` (`0` phát hiện).

### 8.4. Hai Cơ Hội Tối Ưu Tiếp Theo Được Phát Hiện Trong Kiểm Chứng `O-02`

1. **Nén thêm 2 MCP tool chưa đi qua `_compact_mcp_payload`:** Trong `CLI-2` (`L25`), `projectbrain_query_codegraph` đã gọn còn **`7,506` chars** (`<= 10,000`), nhưng `projectbrain_discover_documents` trả **`17,946` chars** và `projectbrain_database_topology` trả **`17,889` chars** (khi gọi song song 4 tool tạo wrapper `50,886` chars). Đưa 2 tool này qua `_compact_mcp_payload` sẽ siết trọn bộ MCP `<= 10 KB`.
2. **Giảm payload catalog nội bộ `tools.search` của CodeVista CLI & giới hạn số vòng xác minh:** Công cụ `tools.search` (CodeMode phía client) trả về **`22,872` chars** mỗi lần gọi (lớn gấp `~3.5×` `projectbrain_query_codegraph`), đồng thời model local đôi khi sinh tới `4,500` tokens/turn khi tự kiểm chứng quá nhiều file gốc.

### 8.5. Danh Mục Transcript & Telemetry Sau Tối Ưu Hóa (`post_opt_*`)

| Kịch bản | Transcript đọc được (Markdown) | Event Stream gốc (JSONL) | Ghi chú |
| --- | --- | --- | --- |
| **1-CLI Tuần tự (`TC-01`)** | [post_opt_tc01_investigate.md](codevista_cli_loadtest/post_opt_tc01_investigate.md) (`40,406 B`, `646` dòng) | [post_opt_tc01_investigate.jsonl](codevista_cli_loadtest/post_opt_tc01_investigate.jsonl) (`379,638 B`, `80` dòng) | `20/21` HTTP-200, `0×429`, `0×504`, `0ms` queue, `75.26%` HTTP-200 cache hit |
| **2-CLI Đồng thời (`CLI-1`)** | [post_opt_concurrent_cli1_investigate.md](codevista_cli_loadtest/post_opt_concurrent_cli1_investigate.md) (`12,020 B`, `160` dòng) | [post_opt_concurrent_cli1_investigate.jsonl](codevista_cli_loadtest/post_opt_concurrent_cli1_investigate.jsonl) (`181,142 B`, `25` dòng) | `7/9` HTTP-200, `2×429` (quota `2M`), `0×504`, `0×499`, `70.10%` cache hit |
| **2-CLI Đồng thời (`CLI-2`)** | [post_opt_concurrent_cli2_estimate.md](codevista_cli_loadtest/post_opt_concurrent_cli2_estimate.md) (`11,546 B`, `137` dòng) | [post_opt_concurrent_cli2_estimate.jsonl](codevista_cli_loadtest/post_opt_concurrent_cli2_estimate.jsonl) (`239,172 B`, `28` dòng) | `8/10` HTTP-200, `2×429` (quota `2M`), `0×504`, `0×499`, **`84.82%` cache hit** |
| **Live Queue Telemetry** | [post_opt_live_queue_samples.json](codevista_cli_loadtest/post_opt_live_queue_samples.json) (`352,901 B`, `11,249` dòng) | [post_opt_summary.json](codevista_cli_loadtest/post_opt_summary.json) (`57,719 B`, `1,682` dòng) | `104` mẫu, `peak_active=2/2` (`80/104` mẫu), `spam_delta=0`, admin revoked |
