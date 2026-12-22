# Hướng Dẫn Cài Đặt, Cài Đặt Lại & Nâng Cấp Server Project-Brain GES

> **Song ngữ VI / EN Operator Runbook (`develop-ges`, Option A `:8090`)**
> Triển khai chuyên dụng theo từng dự án ODC (`PB_SERVER_MODE=dedicated_project`) song song với instance legacy `:8080` (`projectbrain` / `pb_proj_*`). Instance cũ hoàn toàn **không** bị đụng chạm.
>
> **An toàn bí mật:** Tài liệu **không** chứa mật khẩu, token hay API key thật. Luôn thay mọi placeholder `<SERVER_IP>`, `<MAC_MINI_IP>`, `<STRONG_PASSWORD>`, `<YOUR_PB_PAT>`, `<CHANGE_ME_...>` bằng giá trị sinh cục bộ trên máy chủ.

---

## Thành Phần Bộ Triển Khai (`deploy/ges/`)

| Tệp | Mục đích |
| :--- | :--- |
| [`.env.ges.example`](.env.ges.example) | Mẫu biến môi trường Option A (`projectbrain_ges`, `pb_ges_proj_`, khóa air-gap, Live Graph, Dynamic Workflows, Smart Context) |
| [`projectbrain-ges.service`](projectbrain-ges.service) | Unit `systemd` hardening (`--factory --workers 1 --no-access-log`, `ProtectSystem=strict`, kèm hướng dẫn `systemd --user`) |
| [`nginx-ges.conf`](nginx-ges.conf) | Reverse proxy Nginx TLS-ready (allowlist LAN CIDR, tắt buffering SSE cho `/v1/chat/completions`, `/mcp-http`, `/mcp`, `/pm/`, `/graphify/`, `/workflows/`, nâng cấp WS `/ws/clients/connect`, log `ges_no_query`) |
| [`pf-lmstudio.anchor`](pf-lmstudio.anchor) | Luật tường lửa `pf` trên macOS khóa chặt cổng LM Server của Mac Mini chỉ cho Ubuntu Server & `127.0.0.1` |

---

## 1. Kiến Trúc & Yêu Cầu Hạ Tầng

| Thành phần | Vai trò & Cổng mạng | Yêu cầu tối thiểu |
| :--- | :--- | :--- |
| **Ubuntu Server (`<SERVER_IP>`)** | Chạy `projectbrain-ges.service` trên **`:8090`** (Gateway `/v1`, MCP `/mcp-http`, `/mcp/sse`, Live Graph, Workflows, Web SPA, Client-Kit) | Ubuntu 22.04+, Python **3.10+**, `uv` hoặc `venv`, quyền đọc `PB_PROJECT_WORKSPACE_ROOT` |
| **PostgreSQL 16 (`127.0.0.1:5432`)** | Master DB **`projectbrain_ges`** + Tenant DB **`pb_ges_proj_*`** (cô lập tuyệt đối khỏi `projectbrain` / `pb_proj_*` cũ) | Extension `vector` (`pgvector`) & `pg_trgm` |
| **Mac Mini LM Server (`<MAC_MINI_IP>`)** | Upstream LLM nội bộ qua LAN (**`:8082/v1`** trên môi trường live hiện tại hoặc `:1234/v1` theo mặc định LM Studio) | macOS + LM Studio / LM Server, **`pf-lmstudio.anchor`** chặn truy cập trực tiếp từ máy dev |
| **Windows Client (`pb_runner`)** | Thực thi Dynamic Workflows outbound-only (`ws://`/`wss://` `/ws/clients/connect` + HTTP Long-Poll dự phòng) | Windows 10/11, Python 3.11+, Chrome profile riêng `%LOCALAPPDATA%\PB-Chrome-Profile` |
| **Nginx Reverse Proxy *(tùy chọn)*** | Chấm dứt TLS nội bộ, lọc LAN CIDR, strip spoofable headers, tắt buffering SSE/WS (`nginx-ges.conf`) | Nginx 1.22+, Internal Enterprise CA cert/key cho production |

> **Lưu ý tường lửa Mac Mini (`pf-lmstudio.anchor`):** File mẫu `pf-lmstudio.anchor` mặc định khóa cổng **`1234`** (LM Studio default) và cho phép IP mẫu `192.168.80.70`. Trước khi nạp lên macOS, hãy cập nhật **đúng IP Ubuntu Server** (`<SERVER_IP>`) và **đúng cổng LM Server thực tế** (`8082` hoặc `1234`):
> ```bash
> sudo cp deploy/ges/pf-lmstudio.anchor /etc/pf.anchors/com.ges.lmstudio
> # Thêm 2 dòng sau vào /etc/pf.conf TRƯỚC mọi rule `pass` rộng:
> #   anchor "com.ges.lmstudio"
> #   load anchor "com.ges.lmstudio" from "/etc/pf.anchors/com.ges.lmstudio"
> sudo pfctl -vnf /etc/pf.conf && sudo pfctl -f /etc/pf.conf
> sudo pfctl -e   # bỏ qua nếu pf đã bật
> sudo pfctl -a com.ges.lmstudio -sr
> ```
> Kiểm chứng Zero-Bypass: từ Ubuntu `<SERVER_IP>` gọi `curl -m 5 http://<MAC_MINI_IP>:<LM_PORT>/v1/models` → **HTTP 200**; từ laptop dev gọi cùng URL → **timeout / bị chặn**.

---

## 2. Cài Đặt Mới Từ Đầu (Fresh Install)

### 2.1. Clone Repository & Cài Python `.venv`

```bash
git clone <REPO_URL> /path/to/Project-Brain
cd /path/to/Project-Brain
git checkout develop-ges    # hoặc `main` khi đã phát hành

python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -e .
```

*(Nếu dùng `uv`: `uv venv .venv && uv pip install --python .venv/bin/python -e .`. Tùy chọn OCR offline/GPU xem [../../docs/OCR_LOCAL.md](../../docs/OCR_LOCAL.md).)*

### 2.2. Khởi Tạo Cơ Sở Dữ Liệu PostgreSQL (`projectbrain_ges`)

Chạy trên cụm PostgreSQL 16 (`127.0.0.1:5432`):

```sql
CREATE DATABASE projectbrain_ges OWNER postgres;
\c projectbrain_ges
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
```

- Tenant DB được tạo tự động với tiền tố **`pb_ges_proj_`** (`PB_PROJECT_DB_PREFIX=pb_ges_proj_`), chống xung đột với các DB `pb_proj_*` cũ.
- Khi server khởi động lần đầu, các migration (`016`–`019`), `ensure_gateway_schema()`, bảng `project_doc_folders`, 6 cột telemetry `gateway_audit_logs` và `seed_default_roles()` (`10` role presets) sẽ chạy **idempotent tự động**.

### 2.3. Cấu Hình `.env.ges` (từ `deploy/ges/.env.ges.example`)

```bash
cp deploy/ges/.env.ges.example .env.ges
chmod 600 .env.ges

# Sinh 2 khóa ngẫu nhiên >= 32 byte riêng biệt cho PB_SECRET_KEY và PB_WF_LEASE_SIGNING_KEY:
openssl rand -hex 32
openssl rand -hex 32
```

> **Cảnh báo:** KHÔNG để file `.env` riêng nằm trong thư mục gốc repo (tránh xung đột với `EnvironmentFile=` của `systemd`). **KHÔNG BAO GIỜ** commit `.env.ges`.

#### Bảng giải thích các biến môi trường quan trọng

| Biến môi trường | Giá trị mẫu / Mặc định | Ý nghĩa & Lưu ý vận hành |
| :--- | :--- | :--- |
| `OM_METADATA_BACKEND` | `postgres` | Bắt buộc PostgreSQL cho môi trường GES đa dự án. |
| `OM_PG_HOST` / `OM_PG_PORT` / `OM_PG_DB` | `127.0.0.1` / `5432` / `projectbrain_ges` | Kết nối Master DB riêng biệt của instance `:8090`. |
| `OM_PG_USER` / `OM_PG_PASSWORD` | `postgres` / `<STRONG_PASSWORD>` | Tài khoản PostgreSQL (thay placeholder). |
| `OM_MULTI_DB_ENABLED` | `true` | Bật kiến trúc `1 Project = 1 DB`. |
| `PB_PROJECT_DB_PREFIX` | `pb_ges_proj_` | Tiền tố bắt buộc chống đụng `pb_proj_*` của instance `:8080`. |
| `PB_PUBLIC_BASE_URL` / `PB_PUBLIC_GATEWAY_URL` | `http://<SERVER_IP>:8090` / `.../v1` | Đổi sang `https://...` khi bật TLS trên Nginx. |
| `PB_ODC_LOCAL_ONLY` | `true` | Khóa air-gap: chặn upstream công cộng & connector ngoài. |
| `PB_ALLOW_REGISTRATION` | `false` | Tắt tự đăng ký tài khoản ngoài. |
| `PB_REQUIRE_REST_AUTH` | `true` | Bắt buộc xác thực cho mọi REST endpoint. |
| `PB_SECRET_KEY` | `<64-hex từ openssl rand -hex 32>` | Khóa mã hóa `gateway_upstreams.api_key_enc` và Session Vault (`pbenc:v1:`). |
| `PB_GATEWAY_BLOCK_SECRETS` | `true` | Bật DLP chặn secret trước khi gửi sang LLM. |
| `PB_GATEWAY_AUDIT_MODE` | `metadata_only` | Chỉ lưu metadata kiểm toán (không lưu prompt/response raw). |
| `PB_AUDIT_RETENTION_DAYS` | `30` | Số ngày lưu audit log (`PB_GATEWAY_AUDIT_PREVIEW_CHARS=2000`). |
| `PB_SERVER_MODE` | `dedicated_project` | Bật chế độ dự án chuyên dụng: workspace root fail-closed & lease key `>= 32` byte. |
| `PB_ENGAGEMENT_NAME` | `""` *(tên dự án dễ đọc)* | Nhãn hiển thị trên `GET /graphify/workspace-roots` (không chứa secret). |
| `PB_PROJECT_WORKSPACE_ROOT` | `/srv/projectbrain-ges/workspace` | Root tuyệt đối duy nhất được phép duyệt/build graph & nhập tài liệu. Rỗng/sai trả `503 workspace_root_unconfigured` (không fallback `cwd`). |
| `PB_EXTRA_WORKSPACE_ROOTS` | `""` *(tùy chọn, cách dấu phẩy)* | Các thư mục gốc bổ sung (áp dụng cùng luật fail-closed). |
| `PB_MAX_CONCURRENT_GRAPH_BUILDS` | `2` *(clamp `1..8`)* | Số job build graph song song tối đa (`PB_GRAPH_PREVIEW_MAX_NODES=300`, `PB_GRAPH_PREVIEW_MAX_EDGES=500`). |
| `PB_WF_LEASE_SIGNING_KEY` | `<64-hex từ openssl rand -hex 32>` | Khóa HMAC-SHA256 ký Task Lease dùng 1 lần (`>= 32` byte; fallback sang `PB_SECRET_KEY` nếu để trống). |
| `PB_WF_LEASE_MAX_TTL_SECONDS` | `300` *(clamp `10..1800`)* | Tuổi thọ tối đa của Task Lease. |
| `PB_WF_KILL_SWITCH_TIMEOUT_MS` | `2000` *(clamp `500..5000`)* | Ngân sách thu hồi lease khẩn cấp toàn tuyến. |
| `PB_WF_ALLOWED_CLIENT_CIDRS` | `192.168.80.0/24,127.0.0.1/32` | Dải IP máy trạm `pb_runner` được phép kết nối. |
| `PB_WF_MAX_SCREENSHOT_BYTES` | `5242880` *(5 MiB)* | Giới hạn kích thước artifact/screenshot upload. |
| `PB_WF_ARTIFACTS_ROOT` | `./data/workflow_artifacts` | Thư mục lưu artifact workflow (`PB_WF_ARTIFACT_RETENTION_DAYS=30`). |
| `PB_WF_REQUIRE_TWO_PERSON_APPROVAL` | `false` | Bật `true` để bắt buộc duyệt 2 người cho bước rủi ro cao. |
| `PB_WF_ENABLE_SESSION_VAULT` | `false` | Phase 4 Session Vault mã hóa `pbenc:v1:` (`false` trả `400 feature_not_enabled` khi dùng `project_session_config`). |
| `PB_GATEWAY_SMART_CONTEXT_PROFILE` | *(comment = `off`, sửa được trên UI)* | Profile: `off` \| `balanced` (~24k) \| `weak_local` (~12k) \| `custom`. **Lưu ý:** uncomment trong `.env.ges` sẽ khóa cứng (`403 odc_locked`) trên UI. |
| `PB_GATEWAY_SMART_CONTEXT_TARGET_TOKENS` | *(comment, clamp `4000..60000`)* | Ngân sách token khi dùng `custom` / `weak_local` (`12000`) / `balanced` (`24000`). |
| `PB_GATEWAY_SMART_CONTEXT_AUTO_ENRICH` | *(comment = `false`)* | Bật/tắt tự bơm snippet KB (ACL+DLP-safe; `PB_GATEWAY_SMART_CONTEXT_ENRICH_MAX_TOKENS=1500`). |
| `PB_MCP_MAX_RESPONSE_CHARS` | `10000` *(mặc định trong code `mcp.py`)* | Giới hạn kích thước payload MCP (giảm `51.3 KB → <= 10 KB`, đặt trong `.env.ges` nếu muốn tùy chỉnh). |
| `PB_TRUSTED_PROXIES` | `127.0.0.1` | IP Nginx proxy tin cậy khi parse `X-Forwarded-For` phải-qua-trái. |
| `PB_NO_PROXY` | `localhost,127.0.0.1,192.168.0.0/16,...` | Chống corporate proxy chặn traffic LLM nội bộ. |

*(Lưu ý: ở môi trường ODC air-gapped, giữ nguyên comment đối với `GEMINI_API_KEY`, `OPENAI_API_KEY`, `MINIMAX_API_KEY`.)*

### 2.4. Cài & Khởi Chạy `systemd --user` Service (`projectbrain-ges.service`)

Cách khuyến nghị không cần quyền root (chạy trực tiếp từ workspace repo):

```bash
mkdir -p ~/.config/systemd/user
cp deploy/ges/projectbrain-ges.service ~/.config/systemd/user/projectbrain-ges.service
```

Chỉnh sửa `~/.config/systemd/user/projectbrain-ges.service` theo đúng khối ghi chú `systemd --user` trong file:
- Xóa dòng `User=projectbrain` và `ProtectHome=read-only`.
- Cập nhật `WorkingDirectory=/path/to/Project-Brain`, `EnvironmentFile=/path/to/Project-Brain/.env.ges`, `ReadWritePaths=/path/to/Project-Brain`.
- Cập nhật `ExecStart=/path/to/Project-Brain/.venv/bin/uvicorn projectbrain.server.api:create_app --factory --host 0.0.0.0 --port 8090 --workers 1 --no-access-log --timeout-keep-alive 300`.
- Đổi `WantedBy=multi-user.target` → `WantedBy=default.target`.

Kích hoạt dịch vụ và kiểm tra `/health`:

```bash
systemctl --user daemon-reload
systemctl --user enable --now projectbrain-ges.service
loginctl enable-linger "$USER"    # giữ service chạy sau khi đăng xuất SSH
journalctl --user -u projectbrain-ges.service -n 50 --no-pager

curl -sf http://127.0.0.1:8090/health && echo ""
```

> **Giữ nguyên 2 cờ bắt buộc:** `--workers 1` (đảm bảo `FairConcurrencyQueue` & RPM/TPM chính xác trên 1 event loop) và `--no-access-log` (chống lộ Bearer token / `?token=` vào journald).
>
> **Triển khai bằng System Service (`/etc/systemd/system/`) hoặc Nginx TLS:** sao chép `deploy/ges/projectbrain-ges.service` vào `/etc/systemd/system/` (dùng account `projectbrain` dưới `/opt/projectbrain-ges`). Nếu đặt Nginx (`deploy/ges/nginx-ges.conf`) phía trước, đổi `--host 0.0.0.0` thành `--host 127.0.0.1`, cập nhật CIDR `allow` theo VLAN ODC, bỏ comment khối `ssl_*` nếu bật HTTPS, rồi chạy `sudo nginx -t && sudo systemctl reload nginx`.

### 2.5. Khởi Tạo `admin`, Kết Nối Mac Mini, Tạo Project & Đồng Bộ 10 Role Presets

1. **Đăng nhập, đổi mật khẩu `admin` và xoay vòng token mặc định `pb_tok_admin`** (bắt buộc khi `PB_ODC_LOCAL_ONLY=true`):

```bash
BASE="http://<SERVER_IP>:8090"

curl -s -c /tmp/ges.jar -X POST "$BASE/auth/login" \
  -H 'Content-Type: application/json' \
  -d '{"identifier":"admin","password":"<CURRENT_PASSWORD>"}'

curl -s -b /tmp/ges.jar -X POST "$BASE/auth/change-password" \
  -H 'Content-Type: application/json' \
  -d '{"current_password":"<CURRENT_PASSWORD>","new_password":"<STRONG_PASSWORD>"}'

curl -s -b /tmp/ges.jar -X POST "$BASE/auth/accounts/admin/rotate-token"
rm -f /tmp/ges.jar
```

2. **Nạp token mới vào biến tạm của shell** (không lưu lịch sử shell):

```bash
read -r -s -p "Admin token: " ADMIN_TOKEN && echo
H="Authorization: Bearer $ADMIN_TOKEN"
```

3. **Đăng ký & đồng bộ upstream Mac Mini LM Server + tạo alias model:**

```bash
curl -s -X POST "$BASE/admin/gateway/upstreams" -H "$H" -H 'Content-Type: application/json' \
  -d '{"upstream_id":"macmini-m5","display_name":"Mac Mini M5 Pro LM Server","base_url":"http://<MAC_MINI_IP>:8082/v1","max_concurrent_requests":2,"max_concurrent_per_user":2,"max_queued_per_user":4,"min_request_interval_ms":0,"queue_timeout_seconds":600,"request_timeout_seconds":600}'
curl -s -X POST "$BASE/admin/gateway/upstreams/macmini-m5/test" -H "$H"
curl -s -X POST "$BASE/admin/gateway/upstreams/macmini-m5/sync-models" -H "$H"
curl -s -X POST "$BASE/admin/gateway/models" -H "$H" -H 'Content-Type: application/json' \
  -d '{"alias_id":"ges-coder-fast","display_name":"GES Coder Fast","upstream_id":"macmini-m5","upstream_model_name":"<RAW_MODEL_ID>"}'
```

*(Thay `:8082/v1` bằng `:1234/v1` nếu Mac Mini chạy cổng LM Studio mặc định.)*

4. **Tạo Project & xác nhận 10 Role Presets (66 MCP tools):**
   - Tạo project trên Web UI (`/app/docs` hoặc `/app/admin/gateway`) hoặc qua `POST /master/projects`.
   - Kiểm tra 10 vai trò hệ thống (`admin`, `pm`, `tech_lead`, `ba`, `developer`, `dev_fe`, `dev_be`, `qc`, `trainee`, `auditor`) đã đồng bộ đủ **66 MCP tools** trong **`/app/pm/team` → tab `Bộ Vai trò & MCP`** (hoặc bấm **Đặt lại mặc định** → `POST /admin/gateway/roles/reset-defaults` nếu muốn reset 10 role mặc định về seed chuẩn).

---

## 3. Cài Đặt Lại / Nâng Cấp An Toàn Từ Bản Cũ (Re-Install / Upgrade — Zero Data Loss)

Áp dụng khi nâng cấp từ bản GES trước đó lên `develop-ges` mà **giữ nguyên 100% dữ liệu dự án, tài khoản và service legacy `:8080`**.

### 3.1. Sao Lưu Database (`pg_dump`)

```bash
mkdir -p ~/pb-backups
pg_dump -h 127.0.0.1 -p 5432 -U postgres -d projectbrain_ges -Fc \
  -f ~/pb-backups/projectbrain_ges_$(date +%Y%m%d_%H%M%S).dump
```

*(Nên backup thêm các tenant DB `pb_ges_proj_*` đang hoạt động nếu có thay đổi schema quan trọng.)*

### 3.2. Cập Nhật Mã Nguồn, `.venv` & Biến Môi Trường `.env.ges`

```bash
cd /path/to/Project-Brain
git fetch origin
git checkout develop-ges
git pull --ff-only origin develop-ges

source .venv/bin/activate
pip install -e .
```

So sánh `.env.ges` hiện tại với [`deploy/ges/.env.ges.example`](.env.ges.example) và bổ sung các biến mới còn thiếu:
- `PB_SERVER_MODE=dedicated_project`, `PB_ENGAGEMENT_NAME`, `PB_PROJECT_WORKSPACE_ROOT`, `PB_EXTRA_WORKSPACE_ROOTS`.
- `PB_MAX_CONCURRENT_GRAPH_BUILDS=2`, `PB_GRAPH_PREVIEW_MAX_NODES=300`, `PB_GRAPH_PREVIEW_MAX_EDGES=500`.
- `PB_WF_LEASE_SIGNING_KEY` (`openssl rand -hex 32`), `PB_WF_LEASE_MAX_TTL_SECONDS=300`, `PB_WF_KILL_SWITCH_TIMEOUT_MS=2000`, `PB_WF_ALLOWED_CLIENT_CIDRS`, `PB_WF_MAX_SCREENSHOT_BYTES=5242880`, `PB_WF_ARTIFACTS_ROOT`, `PB_WF_REQUIRE_TWO_PERSON_APPROVAL=false`, `PB_WF_ARTIFACT_RETENTION_DAYS=30`, `PB_WF_ENABLE_SESSION_VAULT=false`.
- `PB_MCP_MAX_RESPONSE_CHARS=10000` (tùy chọn ghi rõ trong `.env.ges`; mặc định trong code đã là `10000`).
- *(Tùy chọn)* `PB_GATEWAY_SMART_CONTEXT_*` — chỉ uncomment nếu muốn **khóa cứng** qua env (`403 odc_locked` trên UI).

### 3.3. Chạy Idempotent Migrations, DDL & Đồng Bộ `10/10` Roles

Toàn bộ migrations/DDL dưới đây đều **idempotent** (an toàn chạy lại nhiều lần, không xóa dữ liệu, không ghi đè role Admin đã tùy chỉnh):
- `src/projectbrain/migrations/016_ges_odc_gateway_ecosystem.sql`
- `src/projectbrain/migrations/017_m8_v2_self_learning.sql`
- `src/projectbrain/migrations/018_graph_build_jobs.sql`
- `src/projectbrain/migrations/019_dynamic_workflows.sql`
- Bảng **`project_doc_folders`** (khởi tạo tự động trong `db.py` / `tenant_manager.py`).
- **6 cột telemetry trên `gateway_audit_logs`** (`context_profile`, `context_tokens_before`, `context_tokens_after`, `context_deduped_tools`, `context_enriched`, `cached_tokens`) qua `ensure_gateway_schema()`.
- **`seed_default_roles()`** tự đồng bộ các quyền mới (bao gồm `docs:import_server`, `docs:manage_folders`, `projectbrain_get_project_pitfalls`, `projectbrain_report_mistake`) vào **`10/10` roles**.

Có thể kích hoạt trực tiếp bằng cách restart service (tự chạy khi boot), hoặc chủ động kiểm chứng trước bằng Python:

```bash
set -a && source .env.ges && set +a
.venv/bin/python - <<'PY'
from projectbrain.gateway.schema import ensure_gateway_schema
from projectbrain.gateway import role_catalog
ensure_gateway_schema()
updated = role_catalog.seed_default_roles()
print("ensure_gateway_schema OK | seed_default_roles updated:", updated)
PY
```

### 3.4. Đồng Bộ Quyền Tài Khoản Cũ & Đặt Lại Mật Khẩu `admin` An Toàn (`getpass`)

- **Đồng bộ tài khoản tạo trước bản vá M8 / Taxonomy:** Mở **`/app/pm/team` → Danh sách thành viên → chọn user → Quyền hạn / MCP**, bấm:
  - **Đặt lại theo Role mặc định** (reset capabilities `docs:*`, `graph:build`, `workflow:*`).
  - **Đặt lại MCP về mặc định vai trò** (nhận đủ tool mới như `projectbrain_get_project_pitfalls`, `projectbrain_report_mistake`, tránh `403` do giao scope cũ).
- **Nếu quên mật khẩu `admin`** (nhập ẩn qua `getpass`, không lưu vào bash history, dùng đúng PBKDF2-HMAC-SHA256 `310,000` vòng lặp của `auth.py` và mở khóa tài khoản nếu bị lock):

```bash
set -a && source .env.ges && set +a
.venv/bin/python - <<'PY'
import getpass, time
from projectbrain.core.db import db
from projectbrain.server.routes.auth import _hash_password

pw = getpass.getpass("New admin password: ")
pw2 = getpass.getpass("Confirm password: ")
assert pw and len(pw) >= 8 and pw == pw2, "Password empty, <8 chars, or mismatch"

pw_hash = _hash_password(pw)
now = int(time.time())
db.execute(
    """
    UPDATE mcp_accounts
    SET password_hash = ?, failed_login_count = 0, locked_until = 0, updated_at = ?
    WHERE username = ?
    """,
    (pw_hash, now, "admin"),
)
print("Admin password reset and unlock completed.")
PY
```

### 3.5. Restart **Duy Nhất** `projectbrain-ges.service`

```bash
# systemd --user:
systemctl --user restart projectbrain-ges.service
systemctl --user status projectbrain-ges.service --no-pager

# (Hoặc system service nếu cài dưới /etc/systemd/system/:)
# sudo systemctl restart projectbrain-ges

curl -sf http://127.0.0.1:8090/health && echo " -> GES :8090 OK"
# Kiểm chứng instance legacy (nếu có) vẫn không bị ảnh hưởng:
curl -sf http://127.0.0.1:8080/health && echo " -> Legacy :8080 OK"
```

---

## 4. Tinh Chỉnh Hiệu Năng Production Cho Gateway (Khuyến Nghị Đã Kiểm Chứng)

Dựa trên kết quả kiểm thử tải thực tế `O-02` (tóm tắt tại [README.md](../../README.md#kết-quả-kiểm-chứng-thực-tế-live-roi-summary)), `proxy.py` áp dụng `max()` xuyên suốt các tầng cho `min_request_interval_ms` và `min()` cho concurrency. **Phải đồng bộ cả 3 tầng** tại `/app/admin/gateway` (và `/app/pm/team`) để tránh nghẽn slot hoặc lỗi tự `HTTP 429`:

| Tầng cấu hình | Tham số | Giá trị khuyến nghị | Tác dụng đã kiểm chứng |
| :--- | :--- | :---: | :--- |
| **Upstream `macmini-m5`** | `max_concurrent_requests` | **`2`** | Khớp năng lực 2 slot song song của Mac Mini M5 Pro. |
| **Upstream `macmini-m5`** | `max_concurrent_per_user` | **`2`** | Mở khóa **`2/2` dual-slot** (`80/104 = 76.9%` mẫu), giảm **`-80.5%`** queue wait (`279.3s → 54.6s`). |
| **Upstream `macmini-m5`** | `max_queued_per_user` | **`4`** | Đệm burst tool-call / đa CLI không rớt sớm. |
| **Upstream `macmini-m5`** | `min_request_interval_ms` | **`0`** | Triệt tiêu lỗi tự `429` cooldown từ request phụ của CodeVista CLI. |
| **Upstream `macmini-m5`** | `queue_timeout_seconds` / `request_timeout_seconds` | **`600` / `600`** | Không cắt `HTTP 504`/`499` sớm ở lượt suy luận sâu. |
| **Project Policy (`project_policies`)** | `min_request_interval_ms` | **`0`** | **Bắt buộc** — nếu quên để `300`, `max()` vẫn áp sàn `300ms`. |
| **User LLM Policy (`user_llm_policies`)** | `min_request_interval_ms` *(+ `max_concurrent_requests=2`)* | **`0`** | **Bắt buộc** — đồng bộ tầng user để `effective_min_request_interval_ms = 0`. |
| **Gateway Settings (`Smart Context`)** | `smart_context_profile` | **`off`** *(Mac Mini 48GB)*<br>**`weak_local`** *(máy yếu 16–24GB)* | `off` giữ prefix KV-cache đơn điệu (`+15.92` → `+21.27 pp` HTTP-200 cache hit trên Mac Mini 48GB). `weak_local` (~12k tok) giảm `-63.2%` tokens & tăng `2.69x` mật độ KV cho máy VRAM thấp. |
| **MCP Compact Guard (`.env.ges` / code)** | `PB_MCP_MAX_RESPONSE_CHARS` | **`10000`** | Cắt payload `query_codegraph` từ `51,343 → 6,482` chars (`-87.4%`) và `cross_source_impact` từ `51,343 → 7,862` chars (`-84.7%`). |

---

## 5. Cài Đặt Client (CodeVista CLI + Client-Kit + Windows `pb_runner`)

### 5.1. Build & Cài `codevista` CLI Từ `code-ges-gen` (`0` skill vendor cũ)

Từ kho mã nguồn `code-ges-gen` (nhánh `codevista-main`, commit `c554ff9e` trở đi đã gỡ 26 skill vendor cũ và đặt `workflows.profile = "off"` mặc định):

```bash
cd /path/to/code-ges-gen
# Truyền CODEVISTA_CHANNEL=prod nếu muốn dùng chung kho credential service-prod.json / codevista.db.
# (Bỏ biến này sẽ build với channel mặc định `codevista-main` và cô lập DB/credential riêng.)
CODEVISTA_CHANNEL=prod CODEVISTA_VERSION=2.4.5 \
  bun run script/build.ts --single --skip-install --skip-web-ui --outdir=dist-l01

install -m 755 dist-l01/codevista ~/.local/bin/codevista
codevista --version
```

### 5.2. Cấu Hình `~/.config/codevista/codevista.json`

Tạo/cập nhật file `~/.config/codevista/codevista.json` (hoặc sao chép trực tiếp bản tự sinh tại **`/app/onboarding`**):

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
  "workflows": {
    "profile": "off"
  },
  "skills": [
    "http://<SERVER_IP>:8090/client-kit/skills/"
  ],
  "mcp": {
    "servers": {
      "projectbrain": {
        "type": "remote",
        "url": "http://<SERVER_IP>:8090/mcp-http",
        "headers": {
          "Authorization": "Bearer <YOUR_PB_PAT>",
          "X-PB-Project-Id": "<PROJECT_ID>"
        },
        "oauth": false,
        "protocol": "auto"
      }
    }
  }
}
```

Đăng nhập và xác minh:

```bash
codevista login --device --gateway-url http://<SERVER_IP>:8090
codevista whoami && codevista auth status --verify
codevista mcp list
```

### 5.3. Cài Đặt Client-Kit (`install.sh` & `install.ps1`)

**macOS / Linux (Bash — đúng cờ `--server-url`, `--target-dir`, `--ide codevista`):**

```bash
curl -fsSL "http://<SERVER_IP>:8090/client-kit/install.sh?ide=codevista" | \
  bash -s -- \
  --server-url "http://<SERVER_IP>:8090" \
  --target-dir "/path/to/workspace" \
  --project-id "<PROJECT_ID>" \
  --token "<YOUR_PB_PAT>" \
  --ide codevista \
  --non-interactive
```

**Windows (PowerShell):**

```powershell
& ([scriptblock]::Create((Invoke-RestMethod "http://<SERVER_IP>:8090/client-kit/install.ps1?ide=codevista"))) `
  -ServerUrl "http://<SERVER_IP>:8090" `
  -TargetDir "C:\path\to\workspace" `
  -ProjectId "<PROJECT_ID>" `
  -Token "<YOUR_PB_PAT>" `
  -Ide codevista `
  -NonInteractive
```

*(Thay `codevista` bằng `cursor`, `claude`, `antigravity`, `codex`, hoặc `all` cho các IDE khác. Lưu ý: gói `bundle.tar.gz` vẫn kèm các skill legacy ngoài `pb-*`; riêng CodeVista CLI nên ưu tiên HTTP Skill Feed `http://<SERVER_IP>:8090/client-kit/skills/` vì `index.json` mặc định `profile=lean` chỉ trả đúng **4 skill `pb-*`**.)*

### 5.4. Cài Đặt Windows Client Runner (`pb_runner`)

Để chạy Dynamic Workflows tự động hóa Web AE trên máy trạm Windows 10/11 (outbound-only WS/Long-Poll, Chrome profile riêng `%LOCALAPPDATA%\PB-Chrome-Profile`, mã đăng ký `pb_enr_*`, System Tray Pause/Stop/Quit), làm theo hướng dẫn chi tiết tại **[../../pb_runner/README-windows.md](../../pb_runner/README-windows.md)**.

---

## 6. Checklist Xác Minh Sau Cài Đặt & Xử Lý Sự Cố Thường Gặp

### 6.1. Checklist Kiểm Chứng Nhanh

```bash
BASE="http://<SERVER_IP>:8090"

# 1. Health & Air-Gap auth lock
curl -sf "$BASE/health" && echo ""                              # 200 OK
curl -s  "$BASE/auth/config"                                    # "allow_registration": false

# 2. HTTP Skill Feed (profile=lean -> đúng 4 skill pb-*)
curl -s  "$BASE/client-kit/skills/index.json"                   # pb-investigate, pb-code-and-test, pb-review-r1, pb-estimate

# 3. Token Savings & Telemetry API (cần Admin/PM token)
curl -s  "$BASE/audit/token-savings?days=7" -H "Authorization: Bearer <ADMIN_TOKEN>"

# 4. Chặn rò rỉ token trên query string tại /v1
curl -s -o /dev/null -w '%{http_code}\n' "$BASE/v1/models?token=<YOUR_PB_PAT>"   # 401
```

Kiểm tra các màn hình Web Console chính trên `http://<SERVER_IP>:8090`:
- **`/app/docs`** — Cây thư mục 11 nhóm (`10-client-qa`), Server Document Picker fail-closed & Auto-Classify.
- **`/app/graph/explorer`** — Live Graph Builder, Dry-Run Preview & 5-phase SSE progress.
- **`/app/workflows`** — Visual Drag-and-Drop Studio, client runner online, Approvals Inbox.
- **`/app/pm/team`** — 10 Role Presets (66 MCP tools), phân quyền override theo user & nút Reset về mặc định vai trò.
- **`/app/admin/audit?tab=usage`** — Dashboard Per-Project & Per-User Token Savings, KV `cached_tokens` & Daily Cap.
- **`/app/admin/audit?tab=policy`** — Global Auth Policy (thay thế hoàn toàn `Identity RBAC (cũ)`).

### 6.2. Xử Lý Sự Cố Thường Gặp

| Triệu chứng / Mã lỗi | Nguyên nhân | Cách khắc phục |
| :--- | :--- | :--- |
| **`503 workspace_root_unconfigured`** | `PB_PROJECT_WORKSPACE_ROOT` rỗng, không tồn tại hoặc service user thiếu quyền đọc (không fallback `cwd`). | Đặt đường dẫn tuyệt đối hợp lệ trong `.env.ges`, cấp quyền đọc cho user chạy service, restart `projectbrain-ges.service`. |
| **`403 odc_locked`** khi lưu Smart Context trên UI | Đã uncomment `PB_GATEWAY_SMART_CONTEXT_*` trong `.env.ges` nên giá trị bị khóa cứng ở tầng env. | Comment lại biến tương ứng trong `.env.ges` rồi restart nếu muốn quản trị động trên `/app/admin/gateway`. |
| **Vẫn dính `HTTP 429` cooldown `300ms` dù đã đặt Upstream = `0ms`** | `proxy.py` tính `max()` qua cả 3 tầng (`gateway_upstreams`, `project_policies`, `user_llm_policies`). | Đặt `min_request_interval_ms = 0` đồng bộ ở cả 3 tầng (xem mục 4). |
| **2 CLI cùng 1 user nghẽn hàng đợi dù Mac Mini có 2 slot** | `max_concurrent_per_user=1` trên `macmini-m5`. | Tăng `max_concurrent_per_user=2`, `max_queued_per_user=4`, `queue_timeout_seconds=600`. |
| **`403` khi gọi `projectbrain_get_project_pitfalls`** | Tài khoản được tạo trước bản vá M8 nên `allowed_tools` cũ bị giao cắt. | Vào `/app/pm/team` → chọn user → bấm **Đặt lại MCP về mặc định vai trò**. |
| **`409 build_lock_conflict`** khi build graph | Đã có job đang chạy trên cùng repo. | Chờ job xong hoặc gọi `POST /graphify/build-jobs/{active_job_id}/cancel`. |
| **`400 feature_not_enabled`** khi chạy workflow | Bước đặt `auth_mode: "project_session_config"` nhưng `PB_WF_ENABLE_SESSION_VAULT=false`. | Giữ `auth_mode: "existing_profile"` hoặc bật `PB_WF_ENABLE_SESSION_VAULT=true` có chủ đích. |
| **CodeVista daemon tự resume session cũ sau timeout** | Bug daemon v2.4.5 giữ session đang dở trong SQLite khi `exit=124`. | Chạy `codevista session delete <session_id>` trước khi `codevista service restart`. |

---

## 7. Tài Liệu Liên Quan

- [../../README.md](../../README.md) — Tổng quan kiến trúc, ROI summary & Quick Start.
- [../../pb_runner/README-windows.md](../../pb_runner/README-windows.md) — Cài đặt & xử lý sự cố Windows `pb_runner`.
- [../../docs/runbooks/ges-live-graph-and-workflows.md](../../docs/runbooks/ges-live-graph-and-workflows.md) — Runbook Live Graph, Kill Switch SOP & Nginx SSE/WS.
- [../../docs/guides/project-brain-gateway-and-mcp-roi-guide.md](../../docs/guides/project-brain-gateway-and-mcp-roi-guide.md) — Hướng dẫn Smart Context & MCP ROI.
