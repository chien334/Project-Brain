# Master To-Do & Phase Delivery Board: GES Live Graph Builder & Dynamic Workflows

> Bảng theo dõi tiến độ tổng thể thay thế Jira cho tính năng **`ges-live-graph-and-workflows`** (nhánh `develop-ges`, pilot `http://192.168.80.70:8090`).
> Tài liệu tham chiếu:
> - **Spec**: [ges-live-graph-and-workflows.spec.md](file:///home/andrew/Documents/local-device/Project-Brain/docs/specs/ges-live-graph-and-workflows.spec.md)
> - **Architecture & DAG Plan**: [ges-live-graph-and-workflows.plan.md](file:///home/andrew/Documents/local-device/Project-Brain/docs/plans/ges-live-graph-and-workflows.plan.md)

---

## 0. 3 Câu hỏi mở từ Spec (Không chặn Phase 1 — Cần chốt trước Phase 2–3)

1. **[ ] OQ-01 — Chính sách Two-Person Approval cho step `risk_level: "high"` (GĐ 2)**
   - Sub-Project nhỏ chỉ có 1 PM: PM tự kích hoạt workflow có step rủi ro cao có được tự duyệt (`PB_WF_REQUIRE_TWO_PERSON_APPROVAL=false`) hay bắt buộc `admin` khác duyệt (`true`)?
   - *Mặc định tạm trong Plan*: biến cấu hình `PB_WF_REQUIRE_TWO_PERSON_APPROVAL=false` (bật được ngay không sửa code).
2. **[ ] OQ-02 — Phân phối Windows `pb_runner` & Chứng chỉ TLS LAN (GĐ 2)**
   - Máy trạm Windows ODC đã có internal CA / HTTPS cho `wss://192.168.80.70:8090/ws/clients/connect` chưa, hay giai đoạn PoC GĐ 2 chạy tạm `ws://` trong VLAN kín `192.168.80.0/24`?
   - *Ảnh hưởng*: có cần nhúng internal CA bundle vào bộ cài `pb_runner.exe` hay không.
3. **[ ] OQ-03 — Thời hạn lưu giữ Artifact & Ảnh chụp màn hình Web AE (GĐ 2–3)**
   - Cần retention mặc định bao nhiêu ngày (`14` hay `30` ngày) cho `workflow_artifact_purge_loop` tự dọn dẹp screenshot Web AE?
   - *Mặc định tạm trong Plan*: `PB_WF_ARTIFACT_RETENTION_DAYS=30`.

---

## 1. Tổng quan tiến độ (Overall Progress Summary)

| Giai đoạn | Mô tả ngắn | Trạng thái | Số Task | OpenCode `$0` | AGY (Helium/Neon/Carbon) | Gate 1–2 (`pytest`) | Gate 3 (Live/E2E) | Gate 4 (Review & Carbon Audit) |
|---|---|---|---:|---:|---:|---|---|---|
| **Phase 1** | Trụ cột A: UI Server Source Picker + Live Build SSE + Progressive Graph (`vis.Network`) | `DONE` | 14 (`14/14`) | 7 (`50%`) | 7 (`4/2/1`) | ✅ PASS (286+ tests) | ✅ PASS (:8090 Chrome E2E) | ✅ APPROVED |
| **Phase 2** | Trụ cột B: Client Registry + HMAC Lease + DAG Engine + Windows `pb_runner` Web AE PoC | `DONE` | 16 (`16/16`) | 9 (`56%`) | 7 (`2/2/3`) | ✅ PASS (272/272 P2+DLP) | ✅ PASS (:8090 WS/LP/Kill) | ✅ APPROVED |
| **Phase 3** | Trụ cột B: Air-Gap Visual Drag-and-Drop Workflow Studio (`/app/workflows`) | `DONE` | 10 (`10/10`) | 5 (`50%`) | 5 (`2/2/1`) | ✅ PASS (40/40 P3 + 143/143 Reg) | ✅ PASS (:8090 Air-Gap E2E) | ✅ APPROVED |
| **Phase 4** | Enterprise ODC: Approval Inbox + Session Vault + CodeVista + MCP + M8 v2 Loop | `DONE` | 12 (`12/12`) | 4 (`33%`) | 8 (`4/2/2`) | ✅ PASS (`15/15` P4 + `586/586` Reg + `107/107` Harden) | ✅ PASS (:8090 Chrome E2E) | ✅ APPROVED |
| **TỔNG** | **Toàn bộ chương trình (4 Phase)** | **`52 / 52 (100% DONE)`** | **52** | **25 (`48.1%`)** | **27 (`51.9%`)** | **4/4** | **4/4** | **4/4** |

> **Quy tắc bất biến**:
> - `:8080` tuyệt đối **không đụng vào**; mọi thử nghiệm live chỉ chạy trên `http://192.168.80.70:8090` (`hospital-suite`).
> - Không chuyển Phase tiếp theo nếu **chưa pass 100% cả 4 Gate** (Unit/Security pytest, Regression `227+`, Live/Chrome E2E, và 5-Axis Review + Carbon Security Audit).
> - Kênh OpenCode `lan/qwen4-coding` (`$0.00`) chỉ nhận file nhỏ/mới (`< 58k` context); mọi file monolith (`app.js`, `index.html`, `role_catalog.py`, `extractor.py`, `graphify.py`, `api.py`, `mcp.py`, `mistake_consolidator.py`) và file bảo mật/crypto/audit đều giao AGY Subagents.

---

## 2. Phase 1 — Trụ cột A: UI Server Source Picker + Live Build SSE + Progressive Graph Viewer

### Wave `P1-W1` — Nền tảng song song (6 tasks, 100% file rời nhau)
- [x] **`P1-01`** | `OpenCode $0` (`lan/qwen4-coding`) | Tạo migration `018_graph_build_jobs.sql` (dual SQLite/PG ANSI DDL + 4 indexes).
  - *Phạm vi*: `src/projectbrain/migrations/018_graph_build_jobs.sql`
  - *Tiêu chí xong*: Chạy idempotent 2 lần trên SQLite 3 & PG 16 không lỗi.
- [x] **`P1-02`** | `OpenCode $0` (`lan/qwen4-coding`) | Tạo `workspace_guard.py` (fail-closed root `503`, chặn traversal/prefix/CRLF/`\x00`/symlink, đọc `.git/HEAD` zero-shell, ẩn file nhạy cảm, `browse_directory`, `preview_directory`, `collect_safe_files`).
  - *Phạm vi*: `src/projectbrain/graphify_engine/workspace_guard.py`
  - *Tiêu chí xong*: Thỏa `INV-WF-01..04`, không gọi shell subprocess, `followlinks=False`.
- [x] **`P1-03`** | `OpenCode $0` (`lan/qwen4-coding`) | Cập nhật biến env Dedicated Server + Nginx `/graphify/` SSE (lặp lại đầy đủ strip spoofable headers).
  - *Phạm vi*: `src/projectbrain/core/config.py`, `deploy/ges/.env.ges.example`, `deploy/ges/nginx-ges.conf`
  - *Tiêu chí xong*: Đầy đủ `PB_SERVER_MODE`, `PB_PROJECT_WORKSPACE_ROOT`, `PB_MAX_CONCURRENT_GRAPH_BUILDS`, `PB_GRAPH_PREVIEW_MAX_*`, `PB_WF_*`; `nginx -t` hợp lệ.
- [x] **`P1-04`** | `AGY Helium` | Thêm capability `graph:build` (`code_mcp`), seed CHỈ cho `admin`, `pm`, `tech_lead`; đăng ký `graph_build_jobs` vào `_MASTER_ONLY_TABLES`.
  - *Phạm vi*: `src/projectbrain/gateway/role_catalog.py`, `src/projectbrain/gateway/default_roles_seed.json`, `src/projectbrain/core/db.py`
  - *Tiêu chí xong*: `developer`/`dev_fe`/`dev_be`/`ba`/`qc`/`trainee`/`auditor`/`client` KHÔNG có `graph:build`.
- [x] **`P1-05`** | `AGY Helium` | Đồng bộ `IGNORED_DIRS` (`bin`, `obj`, `target`, `coverage`, `.next`, `.nuxt`, `.turbo`, `.cache`, `.idea`, `.vscode`, `.ssh`, `.aws`, `.gnupg`) + symlink/`is_relative_to` guard cho `scoped_paths`.
  - *Phạm vi*: `src/projectbrain/graphify_engine/extractor.py`
  - *Tiêu chí xong*: Không còn theo symlink ra ngoài `ws_root`.
- [x] **`P1-06`** | `AGY Helium` | Vendor hóa `vis-network.min.js` nội bộ (ghi SHA-256) + tạo CSS riêng `graph_builder.css` (zero-CDN, dark/light, responsive).
  - *Phạm vi*: `src/projectbrain/server/static/vendor/vis-network.min.js`, `src/projectbrain/server/static/modules/graph_builder.css`
  - *Tiêu chí xong*: File tồn tại nội bộ, không tham chiếu external URL, không sửa monolith `style.css`.

### Wave `P1-W2` — Engine + UI Module + Unit Tests (3 tasks, song song OpenCode `$0`)
- [x] **`P1-07`** | `OpenCode $0` (`lan/qwen4-coding`) | Tạo `build_runner.py` (5-phase async runner, semaphore, lock trùng `409`, batch max 20, snapshot top-N theo degree, ring buffer + `Last-Event-ID` + `15s` keepalive, DLP `mask_text()`, `run_graph_build_job_internal()`, `recover_stale_build_jobs()`). *(phụ thuộc: `P1-01..P1-05`)*
  - *Phạm vi*: `src/projectbrain/graphify_engine/build_runner.py`
- [x] **`P1-08`** | `OpenCode $0` (`lan/qwen4-coding`) | Tạo `graph_builder.js` (Modal Source Picker, Dry-Run card, Split-Pane Live Build stepper/KPIs/200-line console, `fetch()`+`ReadableStream` SSE không `?token=`, Cancel, Build History, `DOMPurify`/`textContent`). *(phụ thuộc: `P1-06`)*
  - *Phạm vi*: `src/projectbrain/server/static/modules/graph_builder.js`
- [x] **`P1-09`** | `OpenCode $0` (`lan/qwen4-coding`) | Viết unit tests `test_ges_workspace_guard.py` (fail-closed `503`, traversal/prefix/CRLF/`\x00`, symlink escape, secret denylist, migration `018`). *(phụ thuộc: `P1-01, P1-02, P1-05`)*
  - *Phạm vi*: `tests/test_ges_workspace_guard.py`

### Wave `P1-W3` — Tích hợp hệ thống hiện hữu (1 task AGY Neon)
- [x] **`P1-10`** | `AGY Neon` | Gắn 8 REST/SSE routes + `_require_graph_builder`/`_require_graph_viewer` trong `graphify.py`; cập nhật CSP (bỏ `unpkg.com`), lifespan recovery & giữ `/graphify/workspace-preview` ngoài `_READ_ONLY_POST_ROUTES` trong `api.py`; đổi `<script>` sang local `vis-network.min.js` & thêm nút/drawer `#codeGraphTab` trong `index.html`; gắn bridge `window.PBGraphExplorer` (progressive `vis.DataSet`) trong `app.js`. *(phụ thuộc: `P1-04, P1-06, P1-07, P1-08`)*
  - *Phạm vi*: `src/projectbrain/server/routes/graphify.py`, `src/projectbrain/server/api.py`, `src/projectbrain/server/static/index.html`, `src/projectbrain/server/static/app.js`

### Wave `P1-VERIFY` — Gates 1, 2 & 3
- [x] **`P1-11`** | `OpenCode $0` (`lan/qwen4-coding`) | Viết suite integration/RBAC/SSE `test_ges_ui_graph_builder.py` (ma trận 10 role + `client`, reader `403`, cross-project `403`, lock `409`, semaphore=2, cancel an toàn, crash recovery, SSE replay & no `?token=`, snapshot cap `<=350/<=500`, DLP masking). *(phụ thuộc: `P1-10`)*
  - *Phạm vi*: `tests/test_ges_ui_graph_builder.py`
- [x] **`P1-12`** | `AGY Helium` | Chạy **Gate 1** (Phase 1 pytest + dual SQLite/PG `018`), **Gate 2** (`227+` regression tests), **Gate 3** Live Pilot `http://192.168.80.70:8090` (`hospital-suite`, `:8080` untouched) + Chrome Headless E2E (live SSE build, dev/ba/qc read-only, zero `unpkg.com`, screenshots, dọn dẹp QA). *(phụ thuộc: `P1-09, P1-11`)*
  - *Đầu ra*: `docs/reports/phase1_test_report.json`

### Wave `P1-AUDIT` — Gate 4 (Review & Bảo mật song song)
- [x] **`P1-13`** | `AGY Neon` | 5-Axis Code Review Phase 1 `git diff`. *(phụ thuộc: `P1-12`)*
  - *Đầu ra*: `docs/reviews/phase1_review_signoff.md`
- [x] **`P1-14`** | `AGY Carbon 🔒` | OWASP & `INV-WF-01..06,11,12` Security Audit Phase 1. *(phụ thuộc: `P1-12`)*
  - *Đầu ra*: `docs/security/phase1_security_audit.md`

---

## 3. Phase 2 — Trụ cột B: Client Registry, Scoped Task Lease, DAG Engine & Windows `pb_runner` Web AE PoC

### Wave `P2-W1` — Schema, Validators, Lease Crypto & RBAC (6 tasks song song)
- [x] **`P2-01`** | `OpenCode $0` (`lan/qwen4-coding`) | Tạo `019_dynamic_workflows.sql` (9 bảng chính + `workflow_enrollment_tokens` + `workflow_session_secrets`) + thêm `jsonschema>=4.21`, `websockets>=12.0` vào `pyproject.toml`.
  - *Phạm vi*: `src/projectbrain/migrations/019_dynamic_workflows.sql`, `pyproject.toml`
- [x] **`P2-02`** | `OpenCode $0` (`lan/qwen4-coding`) | Tạo `workflows/__init__.py` & `workflows/schema.py` (Draft 2020-12 validator, cấm remote `$ref`, `<=64KiB`, Kahn topo DAG `<=100` node / `<=250` edge, cycle check).
  - *Phạm vi*: `src/projectbrain/workflows/__init__.py`, `src/projectbrain/workflows/schema.py`
- [x] **`P2-03`** | `OpenCode $0` (`lan/qwen4-coding`) | Tạo `workflows/expression.py` (recursive-descent non-`eval` `{{...}}`, cấm dunder/`__proto__`, depth `<=8`, len `<=512`, ops `<=64`, zero ReDoS).
  - *Phạm vi*: `src/projectbrain/workflows/expression.py`
- [x] **`P2-04`** | `OpenCode $0` (`lan/qwen4-coding`) | Tạo `workflows/builtin_nodes.py` (`server.graphify.build_source`, `server.kb.hybrid_query`, `server.ai.summarize` có nonce boundary, `server.doc.ingest`, logic nodes).
  - *Phạm vi*: `src/projectbrain/workflows/builtin_nodes.py`
- [x] **`P2-05`** | `AGY Carbon 🔒` | Tạo `workflows/lease.py` (enrollment token, `pb_cli_*` hash + `compare_digest`, HMAC-SHA256 `pblease.v1.*`, atomic single-use `consume_task_lease_atomic`, URL prefix & anti-SSRF/IMDS, CIDR check, revoke, immutable audit log).
  - *Phạm vi*: `src/projectbrain/workflows/lease.py`
- [x] **`P2-06`** | `AGY Helium` | Thêm nhóm `workflow_automation` (`workflow:design`, `workflow:run`, `workflow:manage_clients`, `workflow:approve_high_risk`) vào `role_catalog.py` & `default_roles_seed.json` + đăng ký bảng `019` vào `_MASTER_ONLY_TABLES`.
  - *Phạm vi*: `src/projectbrain/gateway/role_catalog.py`, `src/projectbrain/gateway/default_roles_seed.json`, `src/projectbrain/core/db.py`

### Wave `P2-W2` — Registry, DAG Engine & Windows `pb_runner` (4 tasks song song OpenCode `$0`)
- [x] **`P2-07`** | `OpenCode $0` (`lan/qwen4-coding`) | Tạo `client_registry.py` (enroll `pending_approval`, approve/revoke, WS hub + heartbeat 20s/60s + `control.kill` `<2s`, Long-Poll fallback, pause sync) & `artifacts.py` (magic bytes, max 5 MiB, cấm SVG/HTML, jailed path). *(phụ thuộc: `P2-01, P2-02, P2-05`)*
  - *Phạm vi*: `src/projectbrain/workflows/client_registry.py`, `src/projectbrain/workflows/artifacts.py`
- [x] **`P2-08`** | `OpenCode $0` (`lan/qwen4-coding`) | Tạo `dag_engine.py` & `store.py` (CRUD/version/publish/clone, fan-out `<=16`, `all|any` join, retry an toàn, `waiting_approval` + Two-Person flag, DLP hai chiều + prompt-injection strip, SSE bus, kill `<2s`, recovery). *(phụ thuộc: `P2-01..P2-05`)*
  - *Phạm vi*: `src/projectbrain/workflows/dag_engine.py`, `src/projectbrain/workflows/store.py`
- [x] **`P2-09`** | `OpenCode $0` (`lan/qwen4-coding`) | Tạo core outbound-only Windows `pb_runner` (zero inbound ports, WS primary + Long-Poll fallback, heartbeat, pause/stop toggle, local abort `<500ms`). *(phụ thuộc: `P2-02`)*
  - *Phạm vi*: `pb_runner/__init__.py`, `pb_runner/config.py`, `pb_runner/transport.py`, `pb_runner/runner.py`
- [x] **`P2-10`** | `OpenCode $0` (`lan/qwen4-coding`) | Tạo Playwright Web AE executor, `url_guard.py` (`page.route()` + redirect abort), `tray.py`, `requirements-win.txt`, `README-windows.md` (`%LOCALAPPDATA%\PB-Chrome-Profile` phát hiện `chrome_profile_locked` không kill Chrome cá nhân, `cdp_attach_localhost` loopback-only). *(phụ thuộc: `P2-02`)*
  - *Phạm vi*: `pb_runner/url_guard.py`, `pb_runner/web_ae_executor.py`, `pb_runner/tray.py`, `pb_runner/requirements-win.txt`, `pb_runner/README-windows.md`

### Wave `P2-W3` — Routes, Pure-ASGI WS, Nginx & Unit Tests (2 tasks song song)
- [x] **`P2-11`** | `AGY Neon` | Tạo `routes/workflows.py` (REST/SSE + pure-ASGI `WS /ws/clients/connect` auth 5s/CIDR/no `?token=`), gắn vào `api.py` (`_PROTECTED_REST_PREFIXES`, `_PROJECT_SCOPED_PREFIXES`, recovery), cập nhật Nginx `/workflows/` SSE & `/ws/clients/connect` WS upgrade (full header strip). *(phụ thuộc: `P2-06, P2-07, P2-08`)*
  - *Phạm vi*: `src/projectbrain/server/routes/workflows.py`, `src/projectbrain/server/api.py`, `deploy/ges/nginx-ges.conf`
- [x] **`P2-12`** | `OpenCode $0` (`lan/qwen4-coding`) | Viết unit tests `test_wf_dag_engine.py` & `test_pb_runner_mock.py` (schema, cycle, expression, fan-out/join, `server.graphify.build_source`, Mock Runner CI Linux). *(phụ thuộc: `P2-07..P2-10`)*
  - *Phạm vi*: `tests/test_wf_dag_engine.py`, `tests/test_pb_runner_mock.py`

### Wave `P2-VERIFY` — Gates 1, 2 & 3
- [x] **`P2-13`** | `AGY Carbon 🔒` | Viết adversarial security suite `test_wf_security.py` (HMAC tamper/expiry, 10-thread replay race `1×200 / 9×403`, expression fuzzing, DLP block, prompt-injection strip, Kill Switch `<=2000ms`, URL/IMDS SSRF, cross-project PM `403`, `client` `403`, SVG reject). *(phụ thuộc: `P2-11`)*
  - *Phạm vi*: `tests/test_wf_security.py`
- [x] **`P2-14`** | `AGY Helium` | Chạy **Gate 1** (P2 pytest + dual SQLite/PG `019`), **Gate 2** (`227+` + P1 regression), **Gate 3** Live Pilot `:8090` (WS/Long-Poll + mock & Windows 10/11 thật `pb_runner` Web AE PoC + locked profile + cleanup). *(phụ thuộc: `P2-11, P2-12, P2-13`)*
  - *Đầu ra*: `docs/reports/phase2_test_report.json`

### Wave `P2-AUDIT` — Gate 4 (song song)
- [x] **`P2-15`** | `AGY Neon` | 5-Axis Code Review Phase 2 `git diff`. *(phụ thuộc: `P2-14`)*
  - *Đầu ra*: `docs/reviews/phase2_review_signoff.md`
- [x] **`P2-16`** | `AGY Carbon 🔒` | Deep Security Audit Phase 2 (`INV-WF-05..11`, lease crypto, Kill Switch, SSRF, Chrome safety). *(phụ thuộc: `P2-14`)*
  - *Đầu ra*: `docs/security/phase2_security_audit.md`

---

## 4. Phase 3 — Air-Gap Visual Drag-and-Drop Workflow Studio (`/app/workflows`)

### Wave `P3-W1` — UI Modules 100% Zero-CDN (5 tasks song song)
- [x] **`P3-01`** | `OpenCode $0` (`lan/qwen4-coding`) | Tạo `workflow_canvas.js` (SVG bezier edges + draggable DOM nodes, pan/zoom, undo/redo, live status rings, mượt `<=100` node, zero-CDN).
  - *Phạm vi*: `src/projectbrain/server/static/modules/workflow_canvas.js`
- [x] **`P3-02`** | `OpenCode $0` (`lan/qwen4-coding`) | Tạo `workflow_inspector.js` (form tự sinh từ JSON Schema + nested `actions` builder + autocomplete `{{trigger.input.*}}`/`{{steps.<upstream>.output.*}}` + `DOMPurify`/`textContent`).
  - *Phạm vi*: `src/projectbrain/server/static/modules/workflow_inspector.js`
- [x] **`P3-03`** | `OpenCode $0` (`lan/qwen4-coding`) | Tạo `workflow_studio.js` (Dynamic Node Palette, Templates/clone, Version diff/rollback-by-republish, Live Run Monitor SSE + Blob URL screenshot, Kill Run).
  - *Phạm vi*: `src/projectbrain/server/static/modules/workflow_studio.js`
- [x] **`P3-04`** | `OpenCode $0` (`lan/qwen4-coding`) | Tạo `workflow_studio.css` (dark/light tokens, pulse animations, responsive `<=1280px` zero overflow).
  - *Phạm vi*: `src/projectbrain/server/static/modules/workflow_studio.css`
- [x] **`P3-05`** | `AGY Helium` | Nội địa hóa icon sprite/font fallback cho chế độ air-gap offline hoàn toàn.
  - *Phạm vi*: `src/projectbrain/server/static/vendor/airgap-icons.css`, `src/projectbrain/server/static/vendor/fonts/README.md`

### Wave `P3-W2` — Tích hợp SPA & Khóa chặt Zero-CDN CSP
- [x] **`P3-06`** | `AGY Neon` | Gắn route `/app/workflows` (`app.js`), `#btnTabWorkflows` cho `admin`/`pm`/`tech_lead`/`ba`/`qc` (`persona_nav.js`), dọn CDN & inline `<script>` (`index.html`), khóa chặt Zero-CDN CSP `dedicated_project` (`api.py`). *(phụ thuộc: `P3-01..P3-05`)*
  - *Phạm vi*: `src/projectbrain/server/static/app.js`, `src/projectbrain/server/static/modules/persona_nav.js`, `src/projectbrain/server/static/index.html`, `src/projectbrain/server/api.py`

### Wave `P3-VERIFY` — Gates 1, 2 & 3
- [x] **`P3-07`** | `OpenCode $0` (`lan/qwen4-coding`) | Viết `test_wf_studio_airgap.py` (static scan zero CDN URLs, CSP assertions, RBAC `dev_fe`/`client` `403`, template/version/diff API). *(phụ thuộc: `P3-06`)*
  - *Phạm vi*: `tests/test_wf_studio_airgap.py`
- [x] **`P3-08`** | `AGY Helium` | Chạy **Gate 1**, **Gate 2** (`227+` + P1 + P2), **Gate 3** Air-Gap Chrome E2E trên `:8090/app/workflows` (chặn mọi domain ngoài LAN → `0` lỗi tải, `0` CSP violation, drag-drop, dynamic palette, SSE monitor, Blob URL screenshot, dark/light). *(phụ thuộc: `P3-07`)*
  - *Đầu ra*: `docs/reports/phase3_test_report.json`

### Wave `P3-AUDIT` — Gate 4 (song song)
- [x] **`P3-09`** | `AGY Neon` | 5-Axis Code Review Phase 3 `git diff`. *(phụ thuộc: `P3-08`)*
  - *Đầu ra*: `docs/reviews/phase3_review_signoff.md`
- [x] **`P3-10`** | `AGY Carbon 🔒` | Deep Security Audit Phase 3 (`INV-WF-10,11,12`, XSS/DOMPurify, Zero-CDN, Blob URL). *(phụ thuộc: `P3-08`)*
  - *Đầu ra*: `docs/security/phase3_security_audit.md`

---

## 5. Phase 4 — Enterprise ODC Governance, CodeVista Adapter, MCP Tools & M8 v2 Loop

### Wave `P4-W1` — Adapters, Vault, MCP & M8 v2 Hook (5 tasks song song)
- [x] **`P4-01`** | `OpenCode $0` (`lan/qwen4-coding`) | Tạo `workflow_approvals.js` (Approval Inbox `/app/workflows?view=approvals`, bắt buộc ghi chú khi Reject, bell badge hook) + CSS parity 28/28 `wf-*` classes (`P4-HARDEN`).
  - *Phạm vi*: `src/projectbrain/server/static/modules/workflow_approvals.js`, `src/projectbrain/server/static/modules/workflow_studio.css`
  - *Bằng chứng*: `node --check` OK; `missing_classes == []` (46/46), `0` external URLs, live `:8090/static/modules/workflow_studio.css` `200 OK`.
- [x] **`P4-02`** | `OpenCode $0` (`lan/qwen4-coding`) | Tạo CodeVista Client Adapter (`codevista.ide_task` / `codevista.open_and_query`, yêu cầu dev xác nhận cục bộ).
  - *Phạm vi*: `pb_runner/codevista_adapter.py`, `src/projectbrain/workflows/codevista_capability.py`
  - *Bằng chứng*: Draft 2020-12 `VALID: True`; `confirm_callback` fail-closed (`local_dev_confirmation_denied`), `12/12` traversal & `9/9` prompt injection blocked.
- [x] **`P4-03`** | `AGY Carbon 🔒` | Tạo `session_vault.py` (`PB_WF_ENABLE_SESSION_VAULT=true`, mã hóa `encrypt_secret()` `pbenc:v1:`, giải mã RAM-only, không lộ plaintext qua REST/disk).
  - *Phạm vi*: `src/projectbrain/workflows/session_vault.py`
  - *Bằng chứng*: Default `400 feature_not_enabled` / `403` RBAC-first live trên `:8090`; `pbenc:v1:` round-trip + `no-store` PASS.
- [x] **`P4-04`** | `AGY Helium` | Đăng ký 2 MCP tools (`projectbrain_trigger_workflow`, `projectbrain_get_workflow_run`) trong `role_catalog.py`, `default_roles_seed.json`, `ai/mcp.py` (`auditor="__none__"`, `dev*` read-only, `client` denied) + strict ID regex & `urllib.parse.quote` (`P4-HARDEN`).
  - *Phạm vi*: `src/projectbrain/gateway/role_catalog.py`, `src/projectbrain/gateway/default_roles_seed.json`, `src/projectbrain/ai/mcp.py`
  - *Bằng chứng*: 10-role matrix PASS + live `POST /mcp-http` verified; invalid/traversal IDs rejected pre-HTTP/DB (`P1-2` fixed).
- [x] **`P4-05`** | `AGY Helium` | Mở rộng `mistake_consolidator.py` thêm `"workflow_engine"` / `"workflow_failure"` + `ingest_workflow_mistake_report()` (`claim_type="verified_fact"`, `visibility="internal"`, DLP-masked & echo-stripped) + khóa `"workflow_failure"` nội bộ & strip `<pb_wf_untrusted_*>`/`<pb_memory_echo*>` (`P4-HARDEN`).
  - *Phạm vi*: `src/projectbrain/graphify_engine/mistake_consolidator.py`
  - *Bằng chứng*: `P1-1` & `P4-SEC-05` fixed; public `ingest_mistake_report` & MCP `projectbrain_report_mistake` reject `workflow_failure`.

### Wave `P4-W2` — Wiring Integration (2 tasks song song)
- [x] **`P4-06`** | `AGY Neon` | Gắn endpoints Approval Inbox, Session Vault (gated), hook `>=3` lỗi/24h → M8 v2 trong `dag_engine.py`, và `workflow_artifact_purge_loop()` trong `api.py`. *(phụ thuộc: `P4-02..P4-05`)*
  - *Phạm vi*: `src/projectbrain/server/routes/workflows.py`, `src/projectbrain/workflows/dag_engine.py`, `src/projectbrain/server/api.py`
  - *Bằng chứng*: Approval gate, two-person check, vault routes, M8 v2 3-failure hook & purge loop PASS (`15/15` P4 + `586/586` regression).
- [x] **`P4-07`** | `AGY Helium` | Gắn `workflow_approvals.js` & notification bell badge vào `workflow_studio.js`. *(phụ thuộc: `P4-01`)*
  - *Phạm vi*: `src/projectbrain/server/static/modules/workflow_studio.js`
  - *Bằng chứng*: Live `:8090/app/workflows?view=approvals` mounted cleanly, badge `1 -> 0` sau Approve (`phase4_test_report.json`).

### Wave `P4-VERIFY` — Gates 1, 2 & 3
- [x] **`P4-08`** | `OpenCode $0` (`lan/qwen4-coding`) | Viết `test_wf_phase4_enterprise.py` (Approval Inbox, Two-Person Gate, Vault `pbenc:v1:`, CodeVista confirm, MCP RBAC, retention purge, 3 lỗi/24h → Living Pitfalls) + 3 regression tests `P4-HARDEN`. *(phụ thuộc: `P4-06, P4-07`)*
  - *Phạm vi*: `tests/test_wf_phase4_enterprise.py`
  - *Bằng chứng*: `15/15` ban đầu (`20.06s`), sau `P4-HARDEN` **`18/18`** (`107/107` across 5 targeted suites in `55.85s`).
- [x] **`P4-09`** | `AGY Helium` | Chạy **Gate 1**, **Gate 2** (FULL suite `227+` + P1–P4), **Gate 3** Live Pilot Chrome E2E (`/app/workflows?view=approvals`, MCP trigger → gate, Living Pitfalls page update, dọn dẹp QA). *(phụ thuộc: `P4-08`)*
  - *Đầu ra*: `docs/reports/phase4_test_report.json` (`15/15` P4, **`586/586`** full regression in `400.46s`, live `:8090` `157` reqs / `0` external / `0` CSP errors, `:8080` untouched).

### Wave `P4-AUDIT` & `P4-DOCS` — Gate 4 & Bàn giao vận hành
- [x] **`P4-10`** | `AGY Neon` | 5-Axis Code Review Phase 4 `git diff` + `P4-HARDEN` remediation sign-off. *(phụ thuộc: `P4-09`)*
  - *Đầu ra*: `docs/reviews/phase4_review_signoff.md` (**`APPROVED`** sau khi xử lý `P1-1`, `P1-2`, `P1-3`, `P2-1` + `P4-SEC-05`).
- [x] **`P4-11`** | `AGY Carbon 🔒` | Final E2E Enterprise Security Audit (`INV-WF-01..12` + Vault + Two-Person + CodeVista + MCP + M8 v2). *(phụ thuộc: `P4-09`)*
  - *Đầu ra*: `docs/security/phase4_security_audit.md` (**`APPROVED`**, `0C / 0H / 0M / 6L / 6I`, `P4-SEC-02/05/06` đã đóng trong `P4-HARDEN`).
- [x] **`P4-12`** | `OpenCode $0` (`lan/qwen4-coding`) | Viết Operator Runbook & hướng dẫn triển khai Windows `pb_runner` + Kill Switch SOP + đính chính `P2-1` (`confirm_callback`, `?project_id=`, `require_two_person`). *(phụ thuộc: `P4-10, P4-11`)*
  - *Đầu ra*: `docs/runbooks/ges-live-graph-and-workflows.md`

---

## 6. Ghi chú Circuit Breaker & Lịch sử Sign-Off

| Phase | Retry Events (`Stage 1/2/3`) | Reviewer Sign-Off | Carbon Security Sign-Off | Ngày hoàn thành |
|---|---|---|---|---|
| Phase 1 | 0 | APPROVED (`P1-13` + `P1-HARDEN`) | APPROVED (`P1-14` + `P1-SEC-01`) | 2026-12-21 |
| Phase 2 | 0 | APPROVED (`P2-15` + `P2-HARDEN`) | APPROVED (`P2-16` + `P2-HARDEN`) | 2026-12-21 |
| Phase 3 | 0 | APPROVED (`P3-09` + `P3-HARDEN`) | APPROVED (`P3-10` + `P3-HARDEN`) | 2026-12-21 |
| Phase 4 | 0 | APPROVED (`P4-10` + `P4-HARDEN`) | APPROVED (`P4-11` + `P4-HARDEN`) | 2026-12-21 |
