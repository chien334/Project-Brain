# Operator Runbook — Project-Brain Dedicated Per-Project Server (GES)
# Sổ tay Vận hành — Server Chuyên dụng Theo Dự án (GES Live Graph & Dynamic Workflows)

**Phạm vi / Scope:** Phase 1 Live Graph Builder + Phases 2–4 Windows-First Dynamic Workflow Studio, triển khai song song instance `:8080` hiện có trên Ubuntu `192.168.80.70:8090` (Option A).
**Đối tượng / Audience:** Admin hạ tầng ODC, Admin/PM dự án, Tech Lead.
**Bảo mật / Security:** Tài liệu này KHÔNG chứa secret thật. Mọi giá trị `<CHANGE_ME_...>` phải được thay bằng secret do `openssl rand -hex 32` sinh ra trên máy chủ. Không bao giờ commit `.env.ges`.

---

## 1. Tổng quan Dedicated Per-Project Server
### Overview

Mỗi engagement/nhân sự triển khai một instance Project-Brain riêng theo mô hình **fail-closed**:

Each engagement gets its own Project-Brain instance in a **fail-closed** dedicated mode:

| Biến / Env var | Ý nghĩa / Meaning |
|---|---|
| `PB_SERVER_MODE=dedicated_project` | Bật chế độ chuyên dụng: kiểm tra workspace root fail-closed, bắt buộc lease signing key ≥ 32 byte. (`standard` = hành vi shared-server cũ.) |
| `PB_ENGAGEMENT_NAME` | Nhãn engagement dễ đọc (text tự do; **không** chứa secret). Hiển thị qua `GET /graphify/workspace-roots`. |
| `PB_PROJECT_WORKSPACE_ROOT` | Đường dẫn tuyệt đối duy nhất được phép trên server (INV-WF-01). Rỗng/không hợp lệ → mọi endpoint browse/build `/graphify/*` trả `503 workspace_root_unconfigured`. **KHÔNG có fallback theo cwd.** |
| `PB_EXTRA_WORKSPACE_ROOTS` | (Tùy chọn) Các root bổ sung, phân tách bằng dấu phẩy, validate cùng luật fail-closed. |

**Cách ly Sub-Projects / Isolation:**
- Master DB riêng `OM_PG_DB=projectbrain_ges` trên PostgreSQL 16 cùng cluster — tách biệt hoàn toàn với DB `projectbrain` của instance `:8080`.
- `PB_PROJECT_DB_PREFIX=pb_ges_proj_` là prefix **bắt buộc** chống xung đột DB con `pb_proj_*` với instance `:8080`.
- Mỗi Sub-Project là một tenant riêng (`project_id`); tài khoản client-portal (KH) không bao giờ được build graph hay truy cập workflow nội bộ.

---

## 2. Cấu hình `.env` & Khởi động Server Ubuntu
### Configuration & Server Startup

### 2.1. Tạo file cấu hình / Create the config

```bash
# Trên server Ubuntu 192.168.80.70
sudo mkdir -p /opt/projectbrain-ges
cp /opt/projectbrain-ges/repo/deploy/ges/.env.ges.example /opt/projectbrain-ges/.env.ges
chmod 600 /opt/projectbrain-ges/.env.ges
```

Thay toàn bộ placeholder trước khi khởi động / Replace every placeholder before starting:
- `<CHANGE_ME_STRONG_PG_PASSWORD>` — mật khẩu `OM_PG_USER=postgres`.
- `<CHANGE_ME_RUN_openssl_rand_hex_32>` — cho **cả hai** secret sau (sinh bằng `openssl rand -hex 32`, mỗi cái một giá trị khác nhau):
  - `PB_SECRET_KEY` — mã hoá `gateway_upstreams.api_key_enc` (tiền tố `pbenc:v1:`).
  - `PB_WF_LEASE_SIGNING_KEY` — HMAC-SHA256 ký task lease dùng-một-lần (INV-WF-07); **bắt buộc ≥ 32 byte** ở `dedicated_project` mode.

Quy tắc bắt buộc / Mandatory rules:
- **Không** để file `.env` riêng tại `/opt/projectbrain-ges/repo/.env` — systemd `EnvironmentFile=/opt/projectbrain-ges/.env.ges` là **nguồn duy nhất**.
- ODC air-gapped: **không** đặt `GEMINI_API_KEY` / `OPENAI_API_KEY` / `MINIMAX_API_KEY` (giữ nguyên comment).
- Giữ nguyên hard-lock: `PB_ODC_LOCAL_ONLY=true`, `PB_ALLOW_REGISTRATION=false`, `PB_REQUIRE_REST_AUTH=true` (INV-10); DLP `PB_GATEWAY_BLOCK_SECRETS=true`, audit `metadata_only` (INV-11/12).

### 2.2. Khởi động & kiểm tra / Start & verify

- Cổng / Port: **`:8090`** — instance cũ `:8080` chạy **nguyên vẹn, không đụng chạm** / stays fully untouched.
- Migrations **tự chạy idempotent khi khởi động server** / run idempotently at startup:
  - `018_graph_build_jobs.sql` — schema job build graph (chạy lại an toàn, không dup index).
  - `019_dynamic_workflows.sql` — 11 bảng Dynamic Workflows trên Master DB (chạy lại an toàn).
- `seed_default_roles` cũng idempotent: gọi lại sau restart trả `0` và **không ghi đè** các role đã bị Admin chỉnh sửa.
- Kiểm tra nhanh / Smoke test:

```bash
curl -sf http://127.0.0.1:8090/health || echo "server not up"
curl -s  http://127.0.0.1:8090/graphify/workspace-roots -H "Authorization: Bearer <TOKEN>"
```

---

## 3. Nginx Reverse Proxy

Cấu hình tối thiểu cho 3 nhóm route / Minimum config for three route groups:

```nginx
upstream pb_ges { server 127.0.0.1:8090; }

server {
    listen 443 ssl;                # hoặc listen 80 trong VLAN PoC (§3.3)
    server_name pb.internal.local; # hoặc 192.168.80.70:8090 trực tiếp

    # SSE: live graph build + workflow run streams
    # SSE endpoints: /graphify/build-jobs/{id}/stream, /workflows/runs/{id}/stream
    location ~ ^/(graphify|workflows)/.*(/stream)$ {
        proxy_pass http://pb_ges;
        proxy_http_version 1.1;
        proxy_buffering off;
        proxy_cache off;
        proxy_read_timeout 3600s;
        proxy_set_header Connection "";
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    }

    # WebSocket: outbound runner hub (WS-only; token qua header/auth-frame, KHÔNG qua ?token=)
    location /ws/clients/connect {
        proxy_pass http://pb_ges;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_read_timeout 3600s;
    }

    # Còn lại / Everything else
    location / {
        proxy_pass http://pb_ges;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    }
}
```

Lưu ý / Notes:
- `PB_TRUSTED_PROXIES=127.0.0.1` phải chứa IP proxy để parse `X-Forwarded-For` đúng (right-to-left).
- Áp dụng cấu hình / Apply: `sudo nginx -t && sudo systemctl reload nginx` — **luôn** `nginx -t` trước khi reload.
- SSE có thể test bằng: `curl -N -H "Accept: text/event-stream" <URL-stream>`.

### 3.1–3.2. TLS / Chứng chỉ nội bộ vs VLAN kín / Internal CA vs closed VLAN
- **Chính thức / Production:** bắt buộc `https://` + `wss://` với chứng chỉ Internal Enterprise CA. Trên mỗi máy Windows client, trỏ CA bundle trước khi chạy runner:
  ```powershell
  $env:SSL_CERT_FILE = "C:\ProgramData\ProjectBrain\internal-ca.pem"
  $env:REQUESTS_CA_BUNDLE = $env:SSL_CERT_FILE
  ```
- **PoC VLAN kín `192.168.80.0/24`:** được phép tạm dùng `http://192.168.80.70:8090` / `ws://` theo chính sách mạng ODC; `PB_PUBLIC_BASE_URL` phải khớp origin thực tế. Nâng cấp lên TLS ngay khi ra khỏi PoC.

---

## 4. Hướng dẫn vận hành GĐ 1: Live Graph Builder
### Phase 1 Operations: Select Root → Dry-Run → Live Build → View Graph

> **Phân quyền / Access:** thao tác build yêu cầu tài khoản **Admin / PM / Tech Lead** có capability `graph:build` (client-portal bị chặn tuyệt đối). Thành viên **Read-only/reader** chỉ xem được graph (`GET /graphify/graph`, `/subgraph`, `/search`). Server có thể khoá ghi toàn cục bằng `PB_READ_ONLY=true`.

### 4.1. Chọn thư mục Server / Select the server directory

```
GET  /graphify/workspace-roots      → danh sách root alias (root_id, label) — không bao giờ lộ đường dẫn OS thật
GET  /graphify/workspace-browse?root_id=primary&rel_path=&project_id=<pid>
```
Nếu `503 workspace_root_unconfigured` → kiểm tra `PB_PROJECT_WORKSPACE_ROOT` trong `.env.ges` (xem §7).

### 4.2. Dry-Run (preview, không ghi gì) / Preview only

```
POST /graphify/workspace-preview
{ "project_id": "<pid>", "root_id": "primary", "rel_path": "my-repo",
  "include_docs": true, "auto_split_docs": false }
```
Preview bị giới hạn theo `PB_GRAPH_PREVIEW_MAX_NODES` (mặc định 300, clamp 50–350) và `PB_GRAPH_PREVIEW_MAX_EDGES` (mặc định 500, clamp 50–599 < `MAX_VIS_EDGES=600`).

### 4.3. Live Build (async, có SSE) / Live build with SSE progress

```
POST /graphify/build-jobs            → 202 Accepted (job_id)
{ "project_id": "<pid>", "source_id": "backend-api", "root_id": "primary",
  "rel_path": "my-repo", "branch": "main", "mode": "full",   # full | delta | git_dirty
  "auto_split_docs": false, "auto_link_sources": false, "cluster_communities": false }
```
- Batch nhiều repo: dùng `items: [...]` (1–20 repo).
- Theo dõi trực tiếp / Stream: `GET /graphify/build-jobs/{job_id}/stream` (SSE) — cấu hình nginx §3.
- Huỷ / Cancel: `POST /graphify/build-jobs/{job_id}/cancel`.
- Song song tối đa / Concurrency: `PB_MAX_CONCURRENT_GRAPH_BUILDS` (mặc định 2, clamp 1–8). Job thứ hai trùng repo đang build → `409 build_lock_conflict` (xem §7).

### 4.4. Xem Graph trực quan / View the graph

- `GET /graphify/graph?project_id=<pid>&source_id=<sid>` (và `/graphify/subgraph`) — UI graph render qua Vis.js trong web UI Project-Brain.
- Sau khi build xong, đối chiếu nhanh bằng `GET /graphify/build-jobs?project_id=<pid>` để xác nhận trạng thái `succeeded`.

---

## 5. Cài đặt & Đăng ký Client Windows 10/11 (`pb_runner`)
### Windows Client Installation & Enrollment

Chi tiết đầy đủ: `pb_runner/README-windows.md`. Tóm tắt vận hành:

### 5.1. Cài đặt / Install (PowerShell, tại thư mục gốc repo)

```powershell
python -m venv .venv-runner
.\.venv-runner\Scripts\Activate.ps1
pip install -r pb_runner\requirements-win.txt
python -m playwright install chromium
```
Yêu cầu: Python 3.11+ (tick *"Add python.exe to PATH"*).

### 5.2. Dedicated Chrome Profile `%LOCALAPPDATA%\PB-Chrome-Profile`

```powershell
New-Item -ItemType Directory -Force -Path "$env:LOCALAPPDATA\PB-Chrome-Profile" | Out-Null
& "$env:ProgramFiles\Google\Chrome\Application\chrome.exe" `
  --user-data-dir="$env:LOCALAPPDATA\PB-Chrome-Profile" "https://ae.internal.local/"
```
- Đăng nhập Web AE/SSO **một lần** vào profile riêng này; **đóng cửa sổ** trước khi chạy workflow (nếu mở, runner trả `chrome_profile_locked` — runner **không bao giờ** `taskkill` Chrome của nhân viên).
- Chrome cá nhân của nhân viên **không bao giờ** bị đụng tới / never touched or killed.
- **CodeVista local confirm (cục bộ trên máy trạm / fail-closed):** trong `pb_runner/codevista_adapter.py`, tác vụ `codevista.ide_task` bắt buộc xác nhận cục bộ qua `confirm_callback` (`require_local_confirm=True` được hardcode trên adapter, **không** thể ghi đè từ payload workflow). Nếu `confirm_callback` là `None` (headless), trả về khác `True`, hoặc phát sinh lỗi, runner lập tức từ chối fail-closed với mã `local_dev_confirmation_denied`. *(Lưu ý phân biệt: OAuth 2.0 PKCE / RFC 8628 Device Flow với `PB_OAUTH_*` — device-code TTL 600s, poll 5s — là cơ chế đăng nhập gateway cho **người dùng cuối**, **không** phải cổng xác nhận cục bộ của CodeVista.)* `auth_mode` mặc định là `existing_profile`; **giữ nguyên** — `project_session_config` chỉ dành cho Phase 4 Session Vault (bật có chủ đích bằng `PB_WF_ENABLE_SESSION_VAULT=true`, mặc định `false` trả `400 feature_not_enabled`).

### 5.3. Đăng ký bằng token `pb_enr_*` dùng một lần / Single-use enrollment

1. **Admin/PM** tạo token đăng ký dùng-một-lần trên Server cho đúng Sub-Project: `POST /workflows/clients/enrollment-tokens`.
2. Trên máy Windows:

```powershell
$env:PB_RUNNER_ENROLLMENT_TOKEN = "pb_enr_REPLACE_WITH_ONE_TIME_TOKEN"
python -m pb_runner.runner --enroll `
  --server-url "https://pb.internal.local" `
  --display-name "WIN-QA-01"
```
3. Runner nhận token `pb_cli_...` → trạng thái **`pending_approval`** (chưa nhận task nào).
4. **Admin/PM** duyệt: `POST /workflows/clients/{client_id}/approve`, đồng thời khoá cứng `allowed_projects` (Sub-Projects được chạy) và `allowed_url_prefixes` (ví dụ `["https://ae.internal.local/app/"]`).

### 5.4. Chạy & điều khiển / Run & control

```powershell
python -m pb_runner.runner --server-url "https://pb.internal.local"
# Options: --config <path>, --transport auto|ws|poll, --paused, --log-level INFO
```
- **Outbound-only:** không mở cổng nào vào máy trạm. Ưu tiên WebSocket `/ws/clients/connect` (Bearer `pb_cli_...` qua header/auth-frame trong 5s đầu — **không bao giờ** `?token=` trên query string); proxy chặn WS → tự chuyển HTTP Long-Poll `/workflows/clients/{client_id}/poll`.
- **System Tray** — màu: 🟢 `Connected` / 🟡 `Paused` (server ngừng giao task mới ngay lập tức) / 🔵 `Busy` / 🔴 `Disconnected`. Chuột phải: **Pause/Resume**, **Stop Current Task (< 500ms, đóng luôn browser tự động)**, **Quit**. Không có Tray (Linux/headless): CLI `[p]` pause, `[s]` stop, `[t]` status, `[q]` quit.

---

## 6. Quy trình Khẩn cấp — Kill Switch SOP
### Emergency Procedures

Mục tiêu / Objective: **Kill Run & Revoke Client trong < 2 giây** (`PB_WF_KILL_SWITCH_TIMEOUT_MS=2000`, clamp 500–5000, INV-WF-09).

### 6.1. Kill một run đang chạy / Kill a running run

```
POST /workflows/runs/{run_id}/kill
{ "reason": "killed_by_operator" }     # quyền: Admin/PM/client-manager của project
```
Engine thu hồi lease ngay trong ngân sách kill-switch; runner đóng tab/browser task trong < 500ms. Theo dõi kết quả: `GET /workflows/runs/{run_id}/stream`.

### 6.2. Thu hồi một client Windows / Revoke a client

```
POST /workflows/clients/{client_id}/revoke
```
Token `pb_cli_...` và toàn bộ lease đang ký bị vô hiệu hoá ngay; WS/poll tiếp theo bị từ chối. Máy trạm chỉ dừng lại an toàn qua tray **Stop Current Task** nếu mạng còn thông.

### 6.3. Thu hồi Session Vault / Revoke captured session data

Khi `PB_WF_ENABLE_SESSION_VAULT=true` (Phase 4), xoá dữ liệu phiên đã lưu ngay:

```
GET    /workflows/session-secrets?project_id=<pid>                  # liệt kê secret_key (giá trị không hiển thị)
DELETE /workflows/session-secrets/{secret_key}?project_id=<pid>     # xoá khỏi vault mã hoá
```

### 6.4. Điều tra sau sự cố / Post-incident review

- **Audit Log** (privacy-first, `metadata_only`): `GET /workflows/audit-logs?project_id=<pid>&limit=100` — lọc theo `event_type`. Retention `PB_AUDIT_RETENTION_DAYS=30`; preview tối đa `PB_GATEWAY_AUDIT_PREVIEW_CHARS=2000`.
- **M8 v2 Living Pitfalls:** xem trang pitfalls tự học tại `GET /learning/pitfalls-page` — ghi nhận mistake/lesson để runner & agent không lặp lại; đối chiếu trước khi chạy lại các bước thất bại / before retrying failed steps.

---

## 7. Bảng Xử lý Sự cố nhanh
### Quick Troubleshooting Matrix

| Mã lỗi / Code | HTTP | Nguyên nhân / Cause | Khắc phục / Fix |
|---|---|---|---|
| `workspace_root_unconfigured` | **503** | `PB_PROJECT_WORKSPACE_ROOT` (hoặc extra roots) rỗng/không hợp lệ trên `.env.ges`; không có cwd fallback. | Đặt absolute path hợp lệ, `chmod` cho service user đọc được, restart server. Verify: `GET /graphify/workspace-roots`. |
| `build_lock_conflict` | **409** | Đã có job build active trên cùng repo (đơn lock per source); response kèm `active_job_id`. | Chờ job hiện tại xong (`GET /graphify/build-jobs`), hoặc `POST /graphify/build-jobs/{active_job_id}/cancel` nếu buộc phải dừng. Tăng `PB_MAX_CONCURRENT_GRAPH_BUILDS` (≤ 8) chỉ khi CPU/RAM cho phép. |
| `chrome_profile_locked` | (client) | Cửa sổ Chrome đang mở `%LOCALAPPDATA%\PB-Chrome-Profile` (`SingletonLock`/`lockfile` còn khoá). Runner **không** `taskkill` Chrome. | Đóng đúng cửa sổ Chrome automation đó (Chrome cá nhân không ảnh hưởng) rồi retry; hoặc dùng `cdp_attach_localhost` (`--remote-debugging-address=127.0.0.1 --remote-debugging-port=9222`) nếu cần giữ cửa sổ mở. |
| `url_blocked_by_lease` | (client) | URL đích/redirect 30x/JS/popup ngoài `allowed_url_prefixes` đã ký trong lease, hoặc trỏ nơi cấm (IMDS `169.254.169.254`, `file://`, wildcard `*`, `..`). | Admin/PM kiểm tra và bổ sung đúng origin + path prefix của Web AE vào `allowed_url_prefixes` của client, rồi cấp lease mới. **Không** nới lỏng prefix ngoài yêu cầu. |
| `two_person_approval_required` | **403** | Bước high-risk yêu cầu duyệt 2 người khi `PB_WF_REQUIRE_TWO_PERSON_APPROVAL=true` hoặc node bật `require_two_person: true`; approval đang chờ. | Admin/PM thứ hai quyết định tại `GET /workflows/approvals?project_id=<pid>` → `POST /workflows/approvals/{approval_id}/decide`. Ghi rõ lý do vào audit. |
| `feature_not_enabled` | **400** | Bước workflow đặt `auth_mode: "project_session_config"` khi Session Vault chưa bật (`PB_WF_ENABLE_SESSION_VAULT=false`, Phase 4). | Giữ `auth_mode: "existing_profile"` ở Phase 2–3; hoặc bật Session Vault có chủ đích rồi mới dùng. |

---

*Tài liệu tham khảo / References: `deploy/ges/.env.ges.example`, `pb_runner/README-windows.md`, `src/projectbrain/server/routes/graphify.py`, `src/projectbrain/server/routes/workflows.py`, migrations `018_graph_build_jobs.sql` & `019_dynamic_workflows.sql`.*

> **Tối ưu token & hướng dẫn sử dụng Gateway / MCP (ROI Guide):** Xem biểu đồ so sánh thực tế Mac Mini M5 Pro + `hospital-suite`, hướng dẫn cấu hình Smart Context (`balanced` / `weak_local`) và quy trình MCP KB tại [`docs/guides/project-brain-gateway-and-mcp-roi-guide.md`](../guides/project-brain-gateway-and-mcp-roi-guide.md).