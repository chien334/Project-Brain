# Báo Cáo Đánh Giá Hệ Thống Toàn Diện — Senior QC System Evaluation Report

- **Mã tác vụ (Task ID):** `QC-EXEC-FULL-PROJECT`
- **Vai trò thực hiện:** Senior QC / Test Engineer (Độc lập, Read-Only Verification trên mã nguồn)
- **Hệ thống đánh giá:** `Project-Brain` (GES ODC Gateway & Enterprise Stakeholder Suite)
- **Workspace & Git Baseline:** `/home/andrew/Documents/local-device/Project-Brain` | branch `main` @ `24e93b5` + working tree Duplicate Cleanup (`7 files, +154 / -2,047`)
- **Môi trường live kiểm chứng:** `http://127.0.0.1:8090` (`projectbrain-ges.service`, PostgreSQL `16.14` DB `projectbrain_ges`) | Production `:8080` (`PID 5551`, untouched)
- **Ngày đánh giá (UTC):** `2026-12-25`
- **Tài liệu đối chiếu:** `docs/qa/qc_full_system_test_suite.md`, `docs/security/security_audit.md`, `docs/reports/test_report.json`

---

## 1. Tóm Tắt Điều Hành (Executive Summary)

Đợt kiểm thử và thẩm định toàn hệ thống `Project-Brain` đã thực hiện **đồng thời hai lớp xác minh độc lập**:
1. **Kiểm chứng trực tiếp trên dịch vụ live (`http://127.0.0.1:8090` + PostgreSQL 16 + Static/JS Gate):**
   - Dịch vụ `projectbrain-ges.service` đang hoạt động ổn định (`active (running)`, `PID 4174007`, bộ nhớ `173.2M`), trả `200 {"status":"ok","service":"projectbrain-py"}` tại `/health`; đồng thời dịch vụ production `:8080` (`PID 5551`) hoàn toàn nguyên vẹn.
   - Cơ sở dữ liệu **PostgreSQL `16.14`** (`projectbrain_ges`) có **91 bảng `public`**, đã áp dụng đầy đủ đến Migration **`021_qc_compare_translation_templates.sql`**; bảng `document_templates` có đủ **26 cột** (13 cột gốc + **13 cột mới của Migration `021`**) và bảo toàn trọn vẹn **`14/14` template `__global__` (`is_builtin=1`)**.
   - OpenAPI `/openapi.json` công bố **334 đường dẫn (397 operations)** phủ đủ 14 phân hệ. Toàn bộ API bảo vệ (`/templates`, `/translate/jobs`, `/qa/comparisons`, `/admin/gateway/upstreams`, `/pm/team/users`, `/v1/models`, `/v1/responses`) đều **fail-closed `401`** khi không có Bearer token.
   - Toàn bộ **15/15 route SPA** (12 route hoạt động + 3 route redirect đã nghỉ hưu) trả `200` HTML chuẩn với **`0` dead tab IDs** (`v3TestingTab`, `memoriesTab`, `searchTab`, `mcpTab`, `pluginsTab`, `aiSettingsTab`).
   - Toàn bộ **`35/35` file JS nội bộ** (`app.js` + 34 file `modules/*.js`) và **`2/2` file vendor JS** (`dompurify.min.js`, `vis-network.min.js`) vượt qua `node --check` với `0` lỗi cú pháp.
   - **Phát hiện live cần ghi nhận trung thực:** Lỗi **`BLIND-OAUTH-HDR-01`** được **tái hiện xác thực trực tiếp trên `:8090`**: các route hợp lệ `/device` (`200`), `/oauth/authorize` (`400`), `POST /oauth/token` (`400`) có đủ header bảo mật + nonce-CSP do `oauth_broker.py` tự gắn, **nhưng** mọi đường dẫn 404/lỗi mặc định FastAPI dưới `/oauth/*` và `/device*` (ví dụ `GET /oauth/nonexistent-qc-probe`, `GET /device/nonexistent-qc-probe`) **thiếu toàn bộ 5 header bảo mật** do `add_security_headers()` tại `src/projectbrain/server/api.py:1739-1748` return sớm trước `setdefault`.

2. **Chạy `pytest` toàn bộ `113/113` tệp kiểm thử trong `tests/` (không bỏ sót phân hệ nào):**
   - **Bộ hồi quy trọng yếu Pillar 1/2/3 hậu dọn trùng lặp (`13` file, `docs/reports/test_report.json`):** **`218 / 218` PASS (`100.0%`, `0` failed, `0` skipped, `101.92s`)** — xác nhận đợt dọn **2,047 dòng trùng lặp** không gây bất kỳ regression nào.
   - **Tổng hợp 14 Phân hệ Master Test Plan (`97` file):** **`1,321` PASS**, `10` FAIL, `1` Collection Error, `1` Timeout (do host `.env` LLM), `16` Skipped (**tỷ lệ đạt `99.10%`** trên tổng số test không bị skip).
   - **Tổng hợp toàn bộ kho mã nguồn (`113` file, gồm cả Suite 15 Core/Plugins/E2E/MiniMax):** **`1,468` PASS**, `16` FAIL, `1` Collection Error, `1` Timeout, `17` Skipped (**tỷ lệ đạt `98.79%`** trên `1,486` test thực thi).
   - **Phân tích trung thực 18 mục không xanh:** Không có bất kỳ lỗ hổng vượt quyền RBAC/IDOR, bypass jail, hay regression tính năng Pillar 1/2/3 nào. Trong 18 mục đó: **4 mục** do rò rỉ biến môi trường `.env` trên máy host (MiniMax API RPM / model deprecated / LLM timeout), **1 mục** do thiếu gói tùy chọn `redis`, **2 mục** do FastAPI `0.168.3` bọc `include_router` thành `_IncludedRouter` làm trượt assertion cũ duyệt `app.routes`, **9 mục** do test/stub/snapshot cũ chưa cập nhật theo chính sách siết bảo mật/RBAC/template mới, **1 mục** cần file artifact cục bộ tạo sẵn trên đĩa, và **1 mục cần điều tra sâu (`test_agent_hub_bootstrap.py:412`)** liên quan độ phủ `hybrid_query` trên 3 nguồn.

> **Khuyến nghị cuối cùng của Senior QC:** **`CONDITIONAL-GO`** cho triển khai **GES ODC Staging / Internal Pilot (`:8090`)** ngay lập tức; yêu cầu hoàn tất 4 điều kiện hardening nhẹ trước khi nâng cấp lên **Full Enterprise Production GA**.

---

## 2. Bảng Điểm Sẵn Sàng Hệ Thống (Overall System Readiness Scorecard)

> **Quy ước đánh giá:**
> - `PASS`: 100% test `pytest` xanh, không phát hiện lỗi chặn.
> - `WARN`: Nghiệp vụ & bảo mật cốt lõi xanh, nhưng còn test legacy bị drift/host-env/optional-dep hoặc có backlog `LOW` / `BLIND-OAUTH-HDR-01` cần xử lý.
> - `FAIL`: Có lỗi `P0` chức năng/bảo mật chặn phát hành (hiện **`0/14`** phân hệ ở trạng thái `FAIL`).

| # | Phân hệ (Subsystem) | Số file `pytest` | Passed | Failed | Error / Timeout | Skipped | Tỷ lệ PASS (thực thi) | Trạng thái | Ghi chú thực thi & Nguyên nhân gốc |
|---|---|---:|---:|---:|---:|---:|---:|---|---|
| **01** | IAM, Auth, 4-Tier Memberships, OAuth PKCE & Offboarding | 9 | **105** | 1 | 1 timeout | 0 | 98.13% | **`WARN`** | OAuth (`43/43`), Hierarchical IAM (`23/23`), Memberships (`6/6`), Full Auth (`9/9`), MCP Auth (`3/3`) đều PASS. 1 fail do FastAPI `0.168.3` `_IncludedRouter` (`test_security_iam_v31.py:388`); 1 timeout host-env LLM (`test_ges_role_catalog.py:354`); live **`BLIND-OAUTH-HDR-01`** xác nhận trên 404 `/oauth/*` & `/device*`. |
| **02** | Fail-Closed Workspace Jailing, Unified SSE Doc Build & 11-Group Taxonomy | 6 | **132** | 0 | 0 | 0 | **100.0%** | **`PASS`** | Toàn bộ `workspace_guard`, `workspace_isolation`, `unified_doc_build`, `doc_taxonomy_and_folders`, `cross_project_doc_import`, `project_sources_isolation` xanh tuyệt đối (`62.40s`). |
| **03** | DMS v2, Versioning, Approvals, Baselines, M9 Doc ACL & Working Sets | 10 | **62** | 0 | 0 | 0 | **100.0%** | **`PASS`** | Toàn bộ 10 suite DMS/Versioning/Governance/M9 ACL/HSG scope filter xanh tuyệt đối (`50.23s`). Theo dõi backlog Low `SEC-P123-08`. |
| **04** | High-Scale RAG, HSG, FTS5 + NumPy 5K Search & Copilot Multi-Turn | 10 | **66** | 2 | 1 error | 0 | 95.65% | **`WARN`** | 5K search (`6/6`), FTS5 (`6/6`), RAG accuracy (`12/12`), Citations (`6/6`), Code context (`7/7`), Local MoE streaming (`16/16` khi chạy riêng) đều PASS. 1 collection error do stub cũ thiếu `extract_keywords` (`test_multilingual_dedup.py:74`); 2 fail do siết `initial_status` (`400`) và cửa sổ multi-turn (`16` vs `20`). |
| **05** | ODC Local AI Gateway Proxy (`/v1/*`), Quotas, Live Queue & Air-Gap DLP | 6 | **126** | 0 | 0 | 0 | **100.0%** | **`PASS`** | Toàn bộ proxy `/v1/*`, Air-Gap DLP, Live Queue, Token Savings, Compactor & Distiller xanh tuyệt đối (`168.77s`). Live `:8090` `/v1/models` & `/v1/responses` fail-closed `401`. |
| **06** | CodeGraph, Graphify AST Build, Branch Diff & Cross-Source Contracts | 17 | **160** | 1 | 0 | 16 | 99.38% | **`WARN`** | 16/17 file xanh tuyệt đối (AST, CP932/GBK/C++ legacy, cross-source linker, branch diff, UI graph builder). 1 fail môi trường cục bộ: `test_live_project_kb.py` yêu cầu file `docs/kb/exports/ProjectBrain_Architecture_Spec.docx` tồn tại sẵn trên đĩa. |
| **07** | BA Suite (Requirements Extraction, Gherkin AC, RTM, Impact Analysis & Spec Studio) | 3 | **15** | 1 | 0 | 0 | 93.75% | **`WARN`** | `test_ba_rtm.py` & `test_ba_llm_extract_and_blind_spots.py` xanh 100%. 1 fail `test_ba_routes.py:236` do FastAPI `0.168.3` `_IncludedRouter` (live `:8090` đã mount đủ 8 path `/ba/*`). |
| **08** | PM Suite (Release Readiness Gate, Waivers, Release Notes, Risk Radar & Team Workbench) | 2 | **8** | 1 | 0 | 0 | 88.89% | **`WARN`** | `test_pm_release.py` xanh 100%. 1 fail `test_pm_kb_routes_v31.py:239` do assertion chuỗi tiêu đề `"Product Requirements Document"` của bản nháp `local_rag` đã đổi format. |
| **09** | QC / Tester Suite & Multi-Member Test Case Compare | 6 | **52** | 2 | 0 | 0 | 96.30% | **`WARN`** | **Pillar 1 `test_qc_compare.py` (`23/23` PASS)**, `test_qc_uat.py`, `test_qc_sanity_validator.py`, `test_tracker_bridges.py`, `test_copilot_unified_and_qc_gen.py` xanh 100%. 2 fail trong `test_qa_uat_routes.py`: (a) `project_id=   ` trả `400` chặt hơn `403`; (b) host `.env` rò `MINIMAX_API_KEY` (`404 MiniMax-Text-01`). Backlog Low `SEC-P123-07`. |
| **10** | Translation Studio & Project Glossary | 1 | **17** | 0 | 0 | 0 | **100.0%** | **`PASS`** | Toàn bộ Pillar 2 (`test_translator_studio.py`: `17/17`, `29.61s`) xanh tuyệt đối — SSE streaming, OOXML/PDF/PPTX, glossary, CWE-1236, `429` rate limit. |
| **11** | Dynamic Uploaded Template Hub (PM / BA / QC) | 1 | **21** | 0 | 0 | 0 | **100.0%** | **`PASS`** | Toàn bộ Pillar 3 (`test_template_hub.py`: `21/21`, `50.95s`) xanh tuyệt đối — upload `.docx`/`.xlsx`, macro gate, RBAC, `__global__` builtin protection, render-export. |
| **12** | Workflow Studio (DAG Engine, Approvals, Runner Leases & Air-Gap) | 5 | **290** | 0 | 0 | 0 | **100.0%** | **`PASS`** | Toàn bộ 5 suite xanh tuyệt đối: `dag_engine` (`42`), `phase4_enterprise` (`18`), `wf_security` (`112`, `195.97s`), `studio_airgap` (`40`), `pb_runner_mock` (`78`). |
| **13** | M8 v2 Hindsight Self-Learning, Client Portal & Onboarding Hub | 7 | **77** | 1 | 0 | 0 | 98.72% | **`WARN`** | 77/78 xanh (gồm stress/duplicates, learning routes, portal, client kit). 1 fail `test_m8_v2_hindsight_self_learning.py:1955` do snapshot cũ `_V31_OPTIONAL_ROUTER_SPECS` chỉ có 7 phần tử (hiện đã bổ sung hợp lệ `templates` & `translate` thành 9). |
| **14** | Cross-Cutting Production, PostgreSQL 16 Multi-DB, Air-Gap UI & Dedup Integrity | 14 | **190** | 1 | 0 | 0 | 99.48% | **`WARN`** | `test_ges_ui_cleanup.py`, `test_ui_routing.py`, Multi-DB, MCP SSE/StreamableHTTP/stdio, `test_security_hardening.py`, `test_v31_contracts_and_guards.py` đều xanh 100%. 1 fail duy nhất: `test_audit_remediation.py` thiếu gói tùy chọn `redis` (`No module named 'redis'`). |
| — | **Tổng cộng 14 Phân hệ Master Plan** | **97** | **1,321** | **10** | **1 err / 1 to** | **16** | **99.10%** | **`WARN`** | **6/14 `PASS` tuyệt đối · 8/14 `WARN` · 0/14 `FAIL`** |
| **15** | *(Bổ sung)* Core Platform, V3 Plugins, E2E & Provider Integration (`tests/` còn lại) | 16 | **147** | 6 | 0 | 1 | 96.08% | **`WARN`** | 2 fail MiniMax live RPM (`test_minimax.py`); 1 heading drift (`test_ai_provider_settings.py:386`); 2 RBAC tightening (`test_agent_hub_bootstrap.py:558`, `test_e2e_v31_suite.py:620`); **1 mục cần điều tra** (`test_agent_hub_bootstrap.py:412` `hybrid_query` khớp 2/3 nguồn). |
| — | **TOÀN BỘ KHO MÃ NGUỒN (`113/113` files)** | **113** | **1,468** | **16** | **1 err / 1 to** | **17** | **98.79%** | **`WARN`** | **Tổng 1,503 test items đã chạy trực tiếp; Gate Pillar 1/2/3 đạt `218/218` (`100%`)** |

---

## 3. Xác Minh Triển Khai Trực Tiếp (Live Deployment Verification)

### 3.1 Dịch vụ Systemd & Cô lập Production
| Hạng mục | Kết quả quan sát thực tế | Đánh giá |
|---|---|---|
| User service `projectbrain-ges.service` (`:8090`) | `active (running)` — `PID 4174007` (`uvicorn projectbrain.server.api:create_app --factory --host 0.0.0.0 --port 8090 --workers 1`), RAM `173.2M`, `EnvironmentFile=.env.ges` | **PASS** |
| `GET http://127.0.0.1:8090/health` | HTTP `200` — `{"status":"ok","service":"projectbrain-py"}` | **PASS** |
| Cô lập instance Production (`:8080`) | `PID 5551` chạy từ `/home/andrew/Documents/ollama/Project-Brain`, uptime nguyên vẹn từ `Dec 23`, `GET :8080/health` -> HTTP `200` `{"status":"ok","service":"projectbrain-py"}` | **PASS** |

### 3.2 PostgreSQL 16 Live Schema & Migration `021` (Read-Only Query trên `projectbrain_ges`)
- **Phiên bản DB:** `PostgreSQL 16.14 (Debian 16.14-1.pgdg12+1) on x86_64-pc-linux-gnu, 64-bit`
- **Tổng số bảng `public`:** **`91` bảng**
- **Lịch sử bảng `_migrations` (mới nhất):**
  - `021_qc_compare_translation_templates.sql` (đã áp dụng)
  - `020_workspace_isolation_and_doc_build.sql`
  - `019_dynamic_workflows.sql`, `018_graph_build_jobs.sql`, `017_m8_v2_self_learning.sql`, `016_ges_odc_gateway_ecosystem.sql`, `015_doc_acl_and_working_sets.sql`, `014_doc_versioning_v2_and_stakeholders.sql`
- **Xác nhận các bảng trọng yếu:** `project_memberships`, `project_doc_build_targets`, `doc_build_jobs`, `qc_testcase_sets`, `qc_testcase_comparisons`, `translation_glossary`, `translation_jobs`, `document_templates` -> **8/8 `EXISTS`**.
- **Cấu trúc bảng `document_templates`:** Tổng **26 cột**, bao gồm 13 cột nền tảng (`id`..`updated_at`) và đủ **13 cột mở rộng của Migration `021`**:
  `format_type`, `category`, `original_filename`, `file_storage_key`, `file_sha256`, `file_size_bytes`, `schema_json`, `sample_preview_md`, `is_default`, `is_active`, `version`, `tags_json`, `updated_by`.
- **Bảo toàn template hệ thống:** `SELECT COUNT(*), SUM(CASE WHEN is_builtin=1 THEN 1 ELSE 0 END) FROM document_templates WHERE project_id='__global__'` -> **`(14, 14)` PASS**.

### 3.3 OpenAPI Endpoint Surface (`/openapi.json`)
- **Tổng đường dẫn (paths):** **`334`** | **Tổng operations (HTTP methods):** **`397`**
- Phân bổ nhóm đường dẫn chính trên live `:8090`:
  `/sources` (42), `/pm` (30), `/workflows` (28), `/auth` (24), `/qa` (21), `/graphify` (19), `/admin` (19), `/dms` (19), `/master` (16), `/v3` (15), `/memory` (14), `/learning` (14), `/translate` (11), `/client-kit` (9), `/kb` (8), `/ba` (8), `/codegraph` (7), `/templates` (7), `/oauth` (6), `/plugins` (5), `/audit` (5), `/portal` (3), `/device` (2), `/health` (1), `/notifications` (1).

### 3.4 Kiểm chứng Xác thực Fail-Closed (Unauthenticated Probing)
| Endpoint | Method | HTTP Status | Phản hồi thực tế | Kết quả |
|---|---|---:|---|---|
| `/templates` | `GET` | **`401`** | `{"detail":"Authentication required: Valid Bearer token required."}` | **PASS** |
| `/translate/jobs` | `GET` | **`401`** | `{"detail":"Authentication required: Valid Bearer token required."}` | **PASS** |
| `/qa/comparisons` | `GET` | **`401`** | `{"detail":"Authentication required: Valid Bearer token required."}` | **PASS** |
| `/admin/gateway/upstreams` | `GET` | **`401`** | `{"detail":"Authentication required: Valid Bearer token required."}` | **PASS** |
| `/pm/team/users` | `GET` | **`401`** | `{"detail":"Authentication required: Valid Bearer token required."}` | **PASS** |
| `/v1/models` | `GET` | **`401`** | `{"error":{"message":"Missing or invalid Authorization Bearer token.",...}}` | **PASS** |
| `/v1/responses` | `POST` | **`401`** | `{"error":{"message":"Missing or invalid Authorization Bearer token.",...}}` | **PASS** |

### 3.5 Kiểm chứng Security Response Headers & Tái hiện `BLIND-OAUTH-HDR-01`
| Endpoint | HTTP | `X-Content-Type-Options` | `X-Frame-Options` | `Referrer-Policy` | `Content-Security-Policy` | Đánh giá |
|---|---:|---|---|---|---|---|
| `/health` | 200 | `nosniff` | `DENY` | `strict-origin-when-cross-origin` | `default-src 'self'; script-src 'self'; ... frame-ancestors 'none'` | **PASS** |
| `/app/qa/compare` | 200 | `nosniff` | `DENY` | `strict-origin-when-cross-origin` | `default-src 'self'; script-src 'self'; ... frame-ancestors 'none'` | **PASS** |
| `/app/translate` | 200 | `nosniff` | `DENY` | `strict-origin-when-cross-origin` | `default-src 'self'; script-src 'self'; ... frame-ancestors 'none'` | **PASS** |
| `/app/templates` | 200 | `nosniff` | `DENY` | `strict-origin-when-cross-origin` | `default-src 'self'; script-src 'self'; ... frame-ancestors 'none'` | **PASS** |
| `/device` | 200 | `nosniff` | `DENY` | `no-referrer` | `default-src 'none'; script-src 'nonce-…'; style-src 'nonce-…'; form-action 'self'; frame-ancestors 'none'` | **PASS** |
| `/oauth/authorize` *(missing/bad params)* | 400 | `nosniff` | `DENY` | `no-referrer` | `default-src 'none'; script-src 'nonce-…'; style-src 'nonce-…'; form-action 'self'; frame-ancestors 'none'` | **PASS** |
| `POST /oauth/token` *(bad body)* | 400 | `nosniff` | `DENY` | `no-referrer` | `default-src 'none'; frame-ancestors 'none'` (+ `Cache-Control: no-store`) | **PASS** |
| `GET /oauth/nonexistent-qc-probe` | **404** | **`None` (THIẾU)** | **`None` (THIẾU)** | **`None` (THIẾU)** | **`None` (THIẾU)** | **`WARN` (`BLIND-OAUTH-HDR-01`)** |
| `GET /device/nonexistent-qc-probe` | **404** | **`None` (THIẾU)** | **`None` (THIẾU)** | **`None` (THIẾU)** | **`None` (THIẾU)** | **`WARN` (`BLIND-OAUTH-HDR-01`)** |

### 3.6 Kiểm chứng SPA Routes, Retired Redirects & Static JS Gate
- **12 Active SPA routes:** `/app/overview`, `/app/copilot`, `/app/docs`, `/app/qa/workbench`, `/app/qa/compare`, `/app/qa/uat`, `/app/qa/rca`, `/app/translate`, `/app/templates`, `/app/workflows`, `/app/learning`, `/app/portal` -> **12/12 trả HTTP `200`**, HTML hợp lệ (`148,587 bytes`), **`0` dead tab IDs**.
- **3 Retired redirect routes:** `/app/platform/qa`, `/app/workspace/memories`, `/app/settings/ai` -> **3/3 trả HTTP `200`** SPA HTML (`148,587 bytes`) để router phía client chuyển hướng sạch, **`0` dead tab IDs** (`v3TestingTab`, `memoriesTab`, `searchTab`, `mcpTab`, `pluginsTab`, `aiSettingsTab`).
- **Kiểm cú pháp JavaScript (`node --check`):**
  - **`35/35` file JS nội bộ PASS** (`src/projectbrain/server/static/app.js` + `34/34` file `src/projectbrain/server/static/modules/*.js`).
  - **`2/2` file vendor JS PASS** (`vendor/dompurify.min.js`, `vendor/vis-network.min.js`).

---

## 4. Xác Minh Đợt Dọn Dẹp Mã Trùng Lặp (Duplicate Cleanup Verification)

Phân tích `git diff --numstat` trên working tree xác nhận **2,047 dòng đã được loại bỏ sạch sẽ** (thêm `154` dòng tái sử dụng dùng chung, giảm ròng **`-1,893` dòng**) trên 7 tệp:

| Tệp nguồn | Thêm (`+`) | Xóa (`-`) | Nội dung dọn trùng lặp đã xác minh |
|---|---:|---:|---|
| `src/projectbrain/server/static/app.js` | 24 | **981** | Gỡ bỏ toàn bộ handler/logic của 6 tab đã nghỉ hưu và luồng thừa trùng lặp với module mới. |
| `src/projectbrain/server/static/index.html` | 0 | **727** | Gỡ bỏ hoàn toàn DOM markup của 6 tab trùng (`v3TestingTab`, `memoriesTab`, `searchTab`, `mcpTab`, `pluginsTab`, `aiSettingsTab`). |
| `src/projectbrain/graphify_engine/qc_compare.py` | 22 | **216** | Gom `_assert_no_office_macros` và bảng chuẩn hóa/alias lặp về helper dùng chung. |
| `src/projectbrain/graphify_engine/template_hub.py` | 55 | **50** | Gom kiểm tra macro OOXML & chuẩn hóa alias về tầng bảo vệ dùng chung (`security_guards`). |
| `src/projectbrain/graphify_engine/translator.py` | 15 | **49** | Loại bỏ bản sao `_assert_no_office_macros` cục bộ, dùng chung guard trung tâm. |
| `src/projectbrain/server/static/modules/spec_studio.js` | 24 | **21** | Dọn logic trùng lặp với module dùng chung. |
| `src/projectbrain/server/static/modules/pm_copilot.js` | 14 | **3** | Điều chỉnh liên kết gọi module sau khi gỡ tab thừa. |
| **Tổng cộng (`7` files)** | **+154** | **-2,047** | **Net `-1,893` dòng** |

**Bằng chứng Zero-Regression hậu dọn trùng lặp:**
1. Chạy lại toàn bộ bộ regression Pillar 1/2/3 gồm 13 file (`test_qc_compare.py`, `test_translator_studio.py`, `test_template_hub.py`, `test_ges_ui_cleanup.py`, `test_ui_routing.py`, `test_qc_uat.py`, `test_qc_sanity_validator.py`, `test_v31_contracts_and_guards.py`, `test_ges_unified_doc_build.py`, `test_fallback_mcp.py`, `test_rag_context_and_accuracy.py`, `test_search_performance_5k.py`, `test_cross_project_doc_import.py`): **`218 / 218` PASS (`0` failed, `0` skipped, `101.92s`)**.
2. `node --check` trên `35/35` file JS nội bộ + `2/2` vendor JS: **`100%` PASS**.
3. Quét trực tiếp HTML từ live `:8090` trên 15 route SPA: **`0/6`** dead tab ID xuất hiện.

---

## 5. Phát Hiện Trung Thực, Giới Hạn Môi Trường Host & Backlog Tồn Đọng

### 5.1 Phát Hiện Bảo Mật & Kiến Trúc (Security & Hardening Findings)

| Mã định danh | Mức độ | Vị trí mã nguồn / Endpoint | Bằng chứng thực tế & Tác động | Trạng thái |
|---|---|---|---|---|
| **`BLIND-OAUTH-HDR-01`** | `LOW` | `src/projectbrain/server/api.py:1739-1748` (`add_security_headers`) | **Đã xác thực live trên `:8090`:** `add_security_headers` bỏ qua hoàn toàn mọi path bắt đầu bằng `/oauth/` hoặc `/device`. Khi FastAPI trả `404`/`422`/`500` mặc định (đã kiểm `GET /oauth/nonexistent-qc-probe` -> `404` và `GET /device/nonexistent-qc-probe` -> `404`), toàn bộ header `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Content-Security-Policy` đều bị thiếu (`None`). **Khắc phục đơn giản:** Bỏ nhánh `return await call_next(request)` sớm vì phần thân middleware vốn đã dùng `response.headers.setdefault(...)`, nên sẽ **không** ghi đè nonce-CSP hay `Referrer-Policy: no-referrer` của `oauth_broker.py` trên các route hợp lệ nhưng vẫn bảo vệ mọi response 404/422/500. | **OPEN (Xác thực Live)** |
| **`SEC-P123-07`** | `LOW` | `src/projectbrain/server/routes/qa_uat.py:1206, 1303` | Hai endpoint có thể kích hoạt LLM (`POST /qa/suggest-testcases-from-diff`, `POST /qa/generate-testcases` khi `use_llm=true`) chưa áp dụng sliding-window rate limiter (`429` + `Retry-After`) như `/translate/*` và `/qa/compare`. | **OPEN (Backlog)** |
| **`SEC-P123-08`** | `LOW` | `src/projectbrain/server/security_guards.py:304-322, 787-793` | (1) `_check_pdf_page_count()` hiện fail-open nếu `pypdf` ném exception với PDF hỏng/mã hóa; (2) `sanitize_spreadsheet_cell()` mới chặn prefix chuẩn `("=", "+", "-", "@", "\t", "\r")`, cần mở rộng cho trường hợp có leading whitespace/Unicode `\u00a0`, `\n`, `|`, và ký tự fullwidth `＝` (`\uff1d`). | **OPEN (Backlog)** |
| **`SEC-08` (Nhóm Info/Low)** | `LOW / INFO` | `api.py:120`, `pm_team.py:2827`, `sources.py:1495`, `doc_build.py:872` | Theo dõi hậu phát hành theo `qc_full_system_test_suite.md`: bổ sung `projectbrain_register_mcp` & `projectbrain_register_external_mcp` vào `_ADMIN_MCP_TOOLS`; chặn `lead` ngang hàng hạ cấp nhau; khóa đọc `GET /sources/shared-bindings` với `doc_reader`; xử lý va chạm basename khi `upload-batch` ZIP lồng thư mục; đồng nhất kiểm quyền trước `404` ở `doc_build.py`. | **TRACKED (Backlog)** |

### 5.2 Phân Loại Minh Bạch Toàn Bộ 18 Mục `pytest` Không Xanh (Trên 1,503 Test Items / 113 Files)

Để tránh che giấu bất kỳ lỗi nào hoặc đánh đồng lỗi môi trường với lỗi ứng dụng, toàn bộ 18 mục không đạt trong lần chạy full-project được phân nhóm rõ ràng với file/dòng/nguyên nhân cụ thể:

#### Nhóm A — Ảnh hưởng từ biến môi trường `.env` trên máy Host (4 mục — KHÔNG phải lỗi logic ứng dụng)
1. `tests/test_ges_role_catalog.py::test_admin_revokes_export_download_on_developer_enforced_live` (**TIMEOUT**, line `354`): Xác nhận bằng `faulthandler` bị treo tại `client.post("/pm/search", ...)` khi event loop chờ phản hồi HTTP từ nhà cung cấp LLM mặc định đọc từ `.env` máy host vì test này không cấu hình `PUT /pm/ai-settings {"provider": "local_rag"}`. Ba test còn lại của file này PASS `3/3` trong `5.92s`.
2. `tests/test_qa_uat_routes.py::test_suggest_testcases_from_diff_multilingual_en_vi_ja` (**FAIL**, line `444`): Kỳ vọng `fallback_reason == "no_llm_api_key"`, thực tế nhận `llm_error:Error code: 404 - The model "MiniMax-Text-01" is no longer available. (2069)` do `.env` máy host có sẵn `MINIMAX_API_KEY`.
3. `tests/test_minimax.py::TestMiniMaxIntegrationEmbed::test_embed_real_api` (**FAIL**, line `431`): Gọi API MiniMax thật và dính giới hạn `RuntimeError: MiniMax embedding error: rate limit exceeded(RPM)`.
4. `tests/test_minimax.py::TestMiniMaxIntegrationEmbed::test_embed_batch_real_api` (**FAIL**, line `444`): Cùng nguyên nhân RPM rate-limit từ API MiniMax thật.

#### Nhóm B — Phụ thuộc tùy chọn / Dữ liệu cục bộ máy test (2 mục — KHÔNG phải lỗi ứng dụng)
5. `tests/test_audit_remediation.py::test_valkey_vector_store_composite_sector_hashes` (**FAIL**, `src/projectbrain/core/vector/valkey.py:18`): `ModuleNotFoundError: No module named 'redis'` (gói tùy chọn `redis` không cài trong `.venv`).
6. `tests/test_live_project_kb.py::test_live_kb_office_artifacts_integrity` (**FAIL**): Kiểm tra tệp xuất cục bộ `docs/kb/exports/ProjectBrain_Architecture_Spec.docx` phải tồn tại sẵn trên đĩa.

#### Nhóm C — Thay đổi phiên bản FastAPI `0.168.3` trong test cũ (2 mục — Route thực tế vẫn hoạt động đủ)
7. `tests/test_security_iam_v31.py::test_include_optional_v31_routers_skips_missing_and_mounts_present` (**FAIL**, line `388`): Assert `'/dms/baselines' in {getattr(r, "path", "") for r in app.routes}`. Trên **FastAPI `0.168.3`**, `app.include_router()` lưu đối tượng bọc `_IncludedRouter` (có `path=None`) thay vì trải phẳng `APIRoute` ở tầng gốc `app.routes`, trong khi `/openapi.json` và HTTP live trên `:8090` đã chứng minh đủ 334 paths (gồm `/dms/baselines`, `/ba/requirements`, `/qa/uat/cycles`).
8. `tests/test_ba_routes.py::test_ba_routes_mounted_crud_revisions_links_and_reanchor` (**FAIL**, line `236`): Cùng nguyên nhân FastAPI `0.168.3` `_IncludedRouter` với `/ba/requirements`.

#### Nhóm D — Test/Stub/Snapshot cũ chưa cập nhật theo các đợt siết chặt bảo mật & kiến trúc mới (9 mục)
9. `tests/test_multilingual_dedup.py` (**COLLECTION ERROR**, line `74-78` -> `106`): Stub giả lập `projectbrain.utils.keyword` thiếu hàm `extract_keywords` mới được `src/projectbrain/memory/hsg.py:31` import.
10. `tests/test_pg_scale_and_silent_rag.py::test_sources_upload_silent_rag_isolation_and_sync_override` (**FAIL**, line `767`): Test cũ gửi `initial_status='approved'`, nay bị từ chối hợp lệ bằng HTTP `400` (`invalid_initial_status: Expected 'draft' or 'active'`) để ngăn vượt quy trình phê duyệt DMS.
11. `tests/test_qa_uat_routes.py::test_qa_routes_mounted_rbac_client_403_and_required_project_id` (**FAIL**, line `169`): `GET /qa/uat/cycles?project_id=   ` nay trả `400 Bad Request` (chặn tham số rỗng/khoảng trắng sớm hơn) thay vì `403` như test cũ kỳ vọng.
12. `tests/test_ges_copilot_multiturn_learning.py::test_multiturn_history_accepted_and_strips_injected_system_roles` (**FAIL**, line `306`): `assert 16 == 20` — giới hạn số lượt lịch sử hội thoại Copilot đã được tinh gọn từ 20 xuống 16 để tối ưu ngữ cảnh.
13. `tests/test_m8_v2_hindsight_self_learning.py::test_ac24_router_specs_unchanged_and_no_fk_dual_ddl` (**FAIL**, line `1955`): Snapshot cứng 7 phần tử trên `_V31_OPTIONAL_ROUTER_SPECS` chưa cộng thêm 2 router hợp lệ của Pillar 2 & 3 (`templates`, `translate`).
14. `tests/test_pm_kb_routes_v31.py::test_pm_generate_doc_backward_compat_templates_m8_and_save_as_doc` (**FAIL**, line `239`): Kỳ vọng chuỗi `"Product Requirements Document"` trong bản nháp `local_rag` PRD đã thay đổi định dạng mẫu.
15. `tests/test_ai_provider_settings.py::test_pm_search_and_generate_doc_without_gemini_key_use_local_rag` (**FAIL**, line `386`): Kỳ vọng `"# Project Status Report"`, thực tế mẫu `local_rag` mới xuất `"# Status Report: ..."`.
16. `tests/test_agent_hub_bootstrap.py::test_rest_hub_discover_bootstrap_and_reader_rbac` (**FAIL**, line `558`): Chính sách RBAC mới siết endpoint cần tối thiểu vai trò `'collaborator'` (`403` với `reader`).
17. `tests/test_e2e_v31_suite.py::test_e2e_v31_full_multi_stakeholder_lifecycle` (**FAIL**, line `620`): Trả `403` thay vì `200` sau đợt siết quyền thành viên 4 tầng (`project_memberships`).

#### Nhóm E — Mục cần Tech Lead điều tra thêm về logic ứng dụng (1 mục)
18. `tests/test_agent_hub_bootstrap.py::test_mcp_zero_touch_bootstrap_and_immediate_cross_source_retrieval` (**FAIL**, line `412`): `AssertionError: Expected all 3 sources in hybrid_query matched_nodes, got {'__shared__', 'backend-api'}` — truy vấn `hybrid_query` chỉ khớp 2/3 nguồn trong kịch bản zero-touch bootstrap. Cần xác minh xem nguồn thứ 3 bị lọc do điểm ngưỡng RAG/scope mới hay là hồi quy nhẹ ở bộ truy xuất cross-source.

---

## 6. Khuyến Nghị Cuối Cùng (Final QC Go / Conditional-Go Recommendation)

### Quyết định chính thức: **`CONDITIONAL-GO`**

- **Phạm vi ĐƯỢC PHÉP phát hành ngay (GO for GES ODC Staging / Internal Pilot `:8090`):**
  - Toàn bộ 3 Pillar mới (**QC Compare `23/23`**, **Translation Studio `17/17`**, **Template Hub `21/21`**) + Bộ hồi quy tổng hợp **`218/218` PASS**, **Workspace Isolation & Doc Build (`132/132`)**, **DMS v2 & M9 ACL (`62/62`)**, **ODC AI Gateway & Air-Gap DLP (`126/126`)**, **Workflow Studio (`290/290`)**, triển khai live `:8090` + PostgreSQL `16.14` Migration `021` + `35/35` JS Air-Gap sạch và dọn `-2,047` dòng trùng lặp đều **ĐẠT chuẩn Enterprise**.
  - Không phát hiện bất kỳ lỗ hổng `CRITICAL` / `HIGH` / `MEDIUM` hay bypass RBAC/Air-Gap/Jail nào. Production `:8080` hoàn toàn an toàn.

- **Điều kiện bắt buộc trước khi nâng cấp lên Full Enterprise Production GA (Pre-GA Action Plan):**
  1. **[P1 — Bảo mật nhanh (<15 phút)] Vá `BLIND-OAUTH-HDR-01` (`src/projectbrain/server/api.py:1739-1748`):** Gỡ nhánh `return` sớm trong `add_security_headers` để `setdefault` gắn đủ `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy`, và `CSP` cho các response `404`/`422`/`500` dưới `/oauth/*` & `/device*` mà không đè nonce-CSP của `oauth_broker.py`.
  2. **[P1 — Điều tra kỹ thuật] Kiểm tra `tests/test_agent_hub_bootstrap.py:412`:** Xác nhận nguyên nhân `hybrid_query` chỉ khớp `{'__shared__', 'backend-api'}` thay vì đủ 3 nguồn trong kịch bản zero-touch bootstrap.
  3. **[P2 — Vệ sinh CI/Test Suite]**
     - Cô lập `MINIMAX_API_KEY` / biến provider trong `tests/conftest.py` (trừ khi bật cờ integration) để loại bỏ 4 lỗi/timeout phụ thuộc `.env` host.
     - Cập nhật 2 test duyệt `app.routes` sang dùng `app.openapi()["paths"]` cho tương thích FastAPI `0.168.3`, bổ sung `extract_keywords` vào stub `test_multilingual_dedup.py`, cập nhật snapshot `_V31_OPTIONAL_ROUTER_SPECS` (9 phần tử) và các assertion legacy đã đổi theo chính sách bảo mật mới.
  4. **[P2 — Hardening Sprint kế tiếp]** Đóng 2 hạng mục Low backlog đã chấp nhận: **`SEC-P123-07`** (rate limit `429` cho 2 endpoint QA LLM) và **`SEC-P123-08`** (`_check_pdf_page_count` fail-closed + mở rộng `sanitize_spreadsheet_cell`).

---

*Báo cáo được tổng hợp 100% từ dữ liệu thực thi thực tế (live HTTP/PostgreSQL 16 + `node --check` + `pytest` trên `113/113` tệp kiểm thử), không sửa đổi bất kỳ tệp mã nguồn ứng dụng nào.*
