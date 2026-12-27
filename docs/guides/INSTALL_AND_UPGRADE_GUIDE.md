# Hướng Dẫn Cài Đặt Mới & Nâng Cấp Phiên Bản Project-Brain (Production Runbook)

> **Phạm vi áp dụng:** Triển khai production Project-Brain (bao gồm GES ODC Local AI Gateway `:8090`, Multi-DB PostgreSQL 16 hoặc SQLite single-node, Live Graph Builder, Unified Document Build, QC Multi-Member Compare, Translation Studio & Template Hub).
>
> **Nguyên tắc bảo mật:** Tài liệu **không** chứa mật khẩu, khóa mã hóa hay token thật. Luôn thay mọi placeholder `<SERVER_IP>`, `<MAC_MINI_IP>`, `<STRONG_PG_PASSWORD>`, `<STRONG_ADMIN_PASSWORD>`, `<YOUR_PB_PAT>` bằng giá trị sinh cục bộ trên máy chủ.

---

## Mục Lục

1. [Tổng quan Kiến trúc & Yêu cầu Hệ thống](#1-tổng-quan-kiến-trúc--yêu-cầu-hệ-thống)
2. [Phần A — Cài đặt mới từ đầu (Fresh Installation)](#2-phần-a--cài-đặt-mới-từ-đầu-fresh-installation)
3. [Phần B — Quy trình Cập nhật Phiên bản Mới (Zero-Drama Version Upgrade Playbook)](#3-phần-b--quy-trình-cập-nhật-phiên-bản-mới-zero-drama-version-upgrade-playbook)
4. [Phần C — Quy trình Rollback Khẩn Cấp](#4-phần-c--quy-trình-rollback-khẩn-cấp)
5. [Phần D — Xử lý Sự cố Thường Gặp (Troubleshooting FAQ)](#5-phần-d--xử-lý-sự-cố-thường-gặp-troubleshooting-faq)

---

## 1. Tổng quan Kiến trúc & Yêu cầu Hệ thống

### 1.1. Yêu cầu Phần cứng & Phần mềm

| Thành phần | Phiên bản / Cấu hình khuyến nghị | Vai trò |
| :--- | :--- | :--- |
| **Hệ điều hành** | **Ubuntu 22.04 LTS** hoặc **Ubuntu 24.04 LTS** (x86_64 / ARM64) | Máy chủ chạy ứng dụng Project-Brain & Nginx |
| **Python & Môi trường ảo** | **Python 3.10 – 3.12** + `uv` *(khuyến nghị)* hoặc `python3 -m venv` (`.venv`) | Runtime FastAPI / Uvicorn (`--factory --workers 1`), bộ parser Office/PDF, Graphify |
| **Cơ sở dữ liệu (Production)** | **PostgreSQL 16** + extension **`pgvector` (`vector`)** & **`pg_trgm`** | Master DB + mô hình `1 Project = 1 Tenant DB` (`OM_MULTI_DB_ENABLED=true`) |
| **Cơ sở dữ liệu (Dev / Single-Node)** | **SQLite 3** (tích hợp sẵn trong Python) | Chế độ không cần hạ tầng PG (`OM_METADATA_BACKEND=sqlite`, file `PB_DB_PATH=projectbrain.db`) |
| **Reverse Proxy** | **Nginx 1.22+** (khuyến nghị TLS nội bộ với Enterprise LAN CA) | Chấm dứt TLS, lọc VLAN CIDR, strip header giả mạo, tắt buffering cho luồng **SSE** & **WebSocket** |
| **LAN Local LM Server *(Tùy chọn)*** | Mac Mini (LM Studio / LM Server `:8082/v1` hoặc `:1234/v1`) hoặc Ollama (`:11434`) | Suy luận LLM / Translation / RAG hoàn toàn nội bộ (air-gapped) |
| **Windows Client `pb_runner` *(Tùy chọn)*** | Windows 10/11, Python 3.11+, Chrome profile riêng `%LOCALAPPDATA%\PB-Chrome-Profile` | Thực thi Dynamic Workflows outbound-only qua `/ws/clients/connect` (xem `pb_runner/README-windows.md`) |

### 1.2. Quy ước Tách Cổng & Cô Lập Instance An Toàn

Khi triển khai **GES ODC (`:8090`)** song song với một instance cũ (`:8080`) trên cùng máy chủ Ubuntu + cùng cụm PostgreSQL 16 (`127.0.0.1:5432`), **bắt buộc** giữ nguyên quy ước cô lập 4 lớp sau để tránh mọi xung đột cổng, database hoặc file `.env`:

| Tài nguyên | Instance Legacy (`:8080`) | Instance GES ODC Production (`:8090`) | Ghi chú cô lập |
| :--- | :--- | :--- | :--- |
| **HTTP Port** | `:8080` | **`:8090`** | Nếu dùng Nginx fronting trên `<SERVER_IP>:8090`, bind Uvicorn về `127.0.0.1:8090` |
| **Master Database** | `projectbrain` | **`projectbrain_ges`** | Tách riêng bảng `master_projects`, `mcp_accounts`, `document_templates`, `doc_build_jobs` |
| **Tenant DB Prefix** | `pb_proj_` | **`pb_ges_proj_`** (`PB_PROJECT_DB_PREFIX=pb_ges_proj_`) | Chống đụng tên Tenant DB khi hai instance tạo cùng `project_id` |
| **Systemd Service & Env** | `projectbrain.service` / `.env` | **`projectbrain-ges.service`** / **`.env.ges`** | **Không** để file `.env` thừa ở gốc repo GES gây ghi đè `EnvironmentFile=.env.ges` |
| **Blob Storage** | Mặc định repo cũ | `PB_TEMPLATES_DIR`, `PB_TRANSLATION_ARTIFACTS_DIR`, `PB_WF_ARTIFACTS_ROOT` | Trỏ về thư mục riêng, quyền `700`/`750`, nằm trong danh sách sao lưu định kỳ |

```text
Client / Browser / CodeVista CLI / Windows pb_runner
        │  HTTP(S) / SSE / WebSocket (:8090, LAN CIDR allowlist)
        ▼
┌────────────────────────────────────────────────────────┐
│ Nginx 1.22+ (ges_no_query log, strip spoofed headers)  │
│  • SSE (no buffer, 3600s): /v1/chat/completions, /mcp* │
│    /pm/, /graphify/, /workflows/, /sources/, /translate/│
│  • WS (Upgrade): /ws/clients/connect                   │
└───────────────────────────┬────────────────────────────┘
                            │ 127.0.0.1:8090
                            ▼
┌────────────────────────────────────────────────────────┐
│ projectbrain-ges.service (Uvicorn --factory --workers 1)│
│  • Auth/RBAC + Workspace Jail (PB_PROJECT_WORKSPACE_ROOT)│
│  • Local Blob Store (Templates, Translations, Workflows)│
└──────────────┬─────────────────────────┬───────────────┘
               │ 127.0.0.1:5432          │ LAN HTTP (NO_PROXY)
               ▼                         ▼
┌───────────────────────────┐  ┌─────────────────────────┐
│ PostgreSQL 16 (pgvector + │  │ Local LM Server (LAN)   │
│ pg_trgm): projectbrain_ges│  │ Mac Mini / Ollama /     │
│ + pb_ges_proj_<tenant>    │  │ LM Studio (:8082/:1234) │
└───────────────────────────┘  └─────────────────────────┘
```

---

## 2. Phần A — Cài đặt mới từ đầu (Fresh Installation)

### Bước 1: Clone Repository & Chọn Nhánh Phát Hành

```bash
# Tạo thư mục triển khai chuẩn (hoặc dùng thư mục người dùng không cần root)
mkdir -p ~/apps
cd ~/apps

git clone <REPO_URL> Project-Brain
cd Project-Brain

# Chọn nhánh phát hành chính thức `main` (hoặc release tag cụ thể, ví dụ: git checkout v1.4.0)
git fetch --all --tags
git checkout main
git pull --ff-only origin main

# Xác nhận commit hiện tại
git log -1 --oneline
```

> Lưu lại đường dẫn tuyệt đối của repo (ví dụ `PB_REPO_DIR="$PWD"`) để dùng nhất quán ở các bước dưới.

---

### Bước 2: Tạo `.venv`, Cài Đặt Phụ Thuộc & Kiểm Tra Thư Viện Office / PDF / PG

Khuyến nghị dùng **`uv`** (nhanh, khóa phiên bản chuẩn theo `uv.lock`) hoặc **`pip`** tiêu chuẩn:

#### Cách 1: Dùng `uv` (Khuyến nghị)

```bash
cd /path/to/Project-Brain

# Cài đặt uv nếu máy chủ chưa có (hoặc copy binary offline khi air-gapped)
# curl -LsSf https://astral.sh/uv/install.sh | sh

uv venv --python 3.12 .venv
uv sync --frozen
```

#### Cách 2: Dùng `python3 -m venv` + `pip`

```bash
cd /path/to/Project-Brain

python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -e .
```

*(Tùy chọn OCR offline CPU/GPU: cài thêm `pip install -e ".[ocr]"` hoặc `pip install -e ".[ocr-onnx]"` — xem thêm `docs/OCR_LOCAL.md`.)*

#### Xác minh nhanh các thư viện Office / PDF / PostgreSQL / FastAPI bắt buộc

```bash
.venv/bin/python - <<'PY'
modules = [
    ("docx", "python-docx (.docx)"),
    ("openpyxl", "openpyxl (.xlsx)"),
    ("pypdf", "pypdf (.pdf)"),
    ("pdfplumber", "pdfplumber (PDF tables)"),
    ("mammoth", "mammoth (.docx HTML/MD)"),
    ("pptx", "python-pptx (.pptx)"),
    ("psycopg2", "psycopg2-binary (PostgreSQL 16)"),
    ("defusedxml", "defusedxml (XML safety)"),
    ("fastapi", "FastAPI"),
    ("uvicorn", "Uvicorn"),
    ("mcp", "MCP SDK"),
    ("websockets", "WebSockets"),
]
failed = []
for mod, label in modules:
    try:
        __import__(mod)
        print(f"[OK]   {mod:<14} - {label}")
    except Exception as exc:
        print(f"[FAIL] {mod:<14} - {label}: {exc}")
        failed.append(mod)
assert not failed, f"Thiếu thư viện bắt buộc: {failed}"
print("\nTất cả thư viện cốt lõi đã sẵn sàng.")
PY
```

---

### Bước 3: Khởi Tạo PostgreSQL 16 (`pgvector` + `pg_trgm`)

Chọn **Cách 1 (Docker — nhanh, cô lập)** hoặc **Cách 2 (Native Ubuntu APT)**.
*(Nếu chỉ chạy Dev/Single-Node bằng SQLite, bỏ qua Bước 3 và đặt `OM_METADATA_BACKEND=sqlite`, `PB_DB_PATH=./data/projectbrain.db` ở Bước 4.)*

#### Cách 1: Khởi chạy PostgreSQL 16 bằng Docker (`pgvector/pgvector:pg16`)

```bash
# Sinh mật khẩu mạnh cho PostgreSQL (lưu lại an toàn để điền vào .env.ges)
PG_PASS="$(openssl rand -base64 24 | tr -dc 'A-Za-z0-9' | head -c 28)"
echo "PG_PASS đã sinh (lưu ngay vào vault của bạn): $PG_PASS"

docker run -d \
  --name pg16-projectbrain \
  --restart unless-stopped \
  -p 127.0.0.1:5432:5432 \
  -e POSTGRES_USER=postgres \
  -e POSTGRES_PASSWORD="$PG_PASS" \
  -e POSTGRES_DB=postgres \
  -v pb_pg16_data:/var/lib/postgresql/data \
  pgvector/pgvector:pg16

# Đợi PostgreSQL sẵn sàng
until docker exec pg16-projectbrain pg_isready -U postgres >/dev/null 2>&1; do sleep 1; done

# Tạo user ứng dụng (hoặc dùng postgres) + tạo Master DB `projectbrain_ges` + bật extensions
docker exec -i pg16-projectbrain psql -U postgres <<'SQL'
CREATE DATABASE projectbrain_ges OWNER postgres;
\c projectbrain_ges
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
\dx
SQL
```

#### Cách 2: Cài đặt PostgreSQL 16 Native trên Ubuntu 22.04 / 24.04

```bash
sudo apt-get update
sudo apt-get install -y postgresql-16 postgresql-16-pgvector postgresql-contrib-16
sudo systemctl enable --now postgresql

# Tạo user riêng (khuyến nghị) hoặc dùng postgres và tạo Master DB
sudo -u postgres psql <<'SQL'
CREATE ROLE pb_ges_user WITH LOGIN CREATEDB PASSWORD '<STRONG_PG_PASSWORD>';
CREATE DATABASE projectbrain_ges OWNER pb_ges_user;
\c projectbrain_ges
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
\dx
SQL
```

> **Lưu ý quyền `CREATEDB`:** Khi bật `OM_MULTI_DB_ENABLED=true`, tài khoản PostgreSQL cấu hình trong `OM_PG_USER` **bắt buộc** có quyền `CREATEDB` (hoặc dùng `postgres`) để tự động khởi tạo các Tenant DB mang tiền tố `pb_ges_proj_*` khi tạo dự án mới.

---

### Bước 4: Cấu Hình File Biến Môi Trường `.env.ges`

```bash
cd /path/to/Project-Brain

# 1. Sao chép mẫu cấu hình GES chuẩn
cp deploy/ges/.env.ges.example .env.ges
chmod 600 .env.ges

# 2. Sinh 2 khóa bí mật 32-byte (64 ký tự hex) RIÊNG BIỆT:
echo "PB_SECRET_KEY=$(openssl rand -hex 32)"
echo "PB_WF_LEASE_SIGNING_KEY=$(openssl rand -hex 32)"

# 3. Tạo sẵn các thư mục workspace & blob storage có phân quyền chặt
mkdir -p /srv/projectbrain-ges/workspace \
         ./data/template_blobs \
         ./data/translation_blobs \
         ./data/workflow_artifacts
chmod 750 ./data/template_blobs ./data/translation_blobs ./data/workflow_artifacts
```

> **Cảnh báo xung đột `.env`:** **KHÔNG** để file `.env` gốc nằm tại thư mục root repo (`/path/to/Project-Brain/.env`). File `.env` gốc có thể bị `python-dotenv` nạp đè hoặc gây nhầm lẫn với `EnvironmentFile=/path/to/Project-Brain/.env.ges` của `systemd`. Kiểm tra và dọn sạch nếu có:
> ```bash
> ls -la /path/to/Project-Brain/.env 2>/dev/null && echo "CẢNH BÁO: Hãy xóa hoặc đổi tên .env!"
> ```
> **KHÔNG BAO GIỜ** commit `.env.ges` lên Git.

Chỉnh sửa `.env.ges` với các giá trị production tối thiểu sau:

```dotenv
# --- Cơ sở dữ liệu PostgreSQL 16 (tách biệt hoàn toàn với :8080) ---
OM_METADATA_BACKEND=postgres
OM_PG_HOST=127.0.0.1
OM_PG_PORT=5432
OM_PG_DB=projectbrain_ges
OM_PG_USER=postgres
OM_PG_PASSWORD=<STRONG_PG_PASSWORD>
OM_MULTI_DB_ENABLED=true
PB_PROJECT_DB_PREFIX=pb_ges_proj_

# --- Origin công khai nội bộ (đổi sang https:// nếu bật TLS trên Nginx) ---
PB_PUBLIC_BASE_URL=http://<SERVER_IP>:8090
PB_PUBLIC_GATEWAY_URL=http://<SERVER_IP>:8090/v1

# --- Khóa Air-Gap & Bắt buộc xác thực REST (Fail-Closed) ---
PB_ODC_LOCAL_ONLY=true
PB_ALLOW_REGISTRATION=false
PB_REQUIRE_REST_AUTH=true

# --- 2 Khóa bí mật >= 32 byte riêng biệt (từ openssl rand -hex 32) ---
PB_SECRET_KEY=<64_HEX_FROM_OPENSSL_1>
PB_WF_LEASE_SIGNING_KEY=<64_HEX_FROM_OPENSSL_2>

# --- Chế độ Dedicated Project & Workspace Jail (BẮT BUỘC đường dẫn tuyệt đối) ---
PB_SERVER_MODE=dedicated_project
PB_ENGAGEMENT_NAME=GES-ODC-Production
PB_PROJECT_WORKSPACE_ROOT=/srv/projectbrain-ges/workspace
# PB_EXTRA_WORKSPACE_ROOTS=/srv/projectbrain-ges/extra-docs

# --- Thư mục lưu Blob Template Hub, Translation Studio & Workflow Artifacts ---
# (Mặc định nếu bỏ trống: .projectbrain/template_blobs và .projectbrain/translation_blobs)
PB_TEMPLATES_DIR=/path/to/Project-Brain/data/template_blobs
PB_TRANSLATION_ARTIFACTS_DIR=/path/to/Project-Brain/data/translation_blobs
PB_WF_ARTIFACTS_ROOT=/path/to/Project-Brain/data/workflow_artifacts

# --- Giới hạn dung lượng Upload (MB) - đồng bộ với Nginx client_max_body_size ---
PB_MAX_UPLOAD_MB=50
PB_TRANSLATE_MAX_MB=25
PB_TEMPLATE_MAX_MB=15
PB_COMPARE_MAX_MB=15
PB_MAX_IMPORT_TOTAL_MB=100

# --- Bảo vệ Proxy & Air-Gap LAN ---
PB_TRUSTED_PROXIES=127.0.0.1
PB_NO_PROXY=localhost,127.0.0.1,192.168.0.0/16,10.0.0.0/8,172.16.0.0/12
PB_WF_ALLOWED_CLIENT_CIDRS=192.168.80.0/24,127.0.0.1/32
```

---

### Bước 5: Cài Đặt & Kích Hoạt `systemd --user` Service (`projectbrain-ges.service`)

Chạy dưới dạng `systemd --user` giúp vận hành trực tiếp từ workspace repo không cần quyền `root` mà vẫn tự khởi động lại sau reboot (nhờ `loginctl enable-linger`).

```bash
mkdir -p ~/.config/systemd/user

REPO_DIR="/path/to/Project-Brain"   # <-- Đổi thành đường dẫn thực tế của bạn

cat > ~/.config/systemd/user/projectbrain-ges.service <<EOF
[Unit]
Description=Project-Brain GES ODC Gateway (:8090)
After=network-online.target postgresql.service
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=${REPO_DIR}
EnvironmentFile=${REPO_DIR}/.env.ges
Environment=PYTHONUNBUFFERED=1
# Lưu ý: Nếu đặt Nginx Reverse Proxy trước cổng 8090, đổi --host 0.0.0.0 thành --host 127.0.0.1
ExecStart=${REPO_DIR}/.venv/bin/uvicorn projectbrain.server.api:create_app --factory --host 127.0.0.1 --port 8090 --workers 1 --no-access-log --timeout-keep-alive 300
Restart=on-failure
RestartSec=5
UMask=0077

# Hardening tương thích systemd --user (không đặt User= hay ProtectHome=read-only)
NoNewPrivileges=true
PrivateTmp=true
RestrictSUIDSGID=true
LockPersonality=true

[Install]
WantedBy=default.target
EOF

# Bật linger để service tiếp tục chạy sau khi đăng xuất SSH và tự chạy khi reboot
loginctl enable-linger "$USER"

# Nạp unit, bật auto-start và khởi chạy ngay
systemctl --user daemon-reload
systemctl --user enable --now projectbrain-ges.service

# Kiểm tra trạng thái & nhật ký khởi động
systemctl --user status projectbrain-ges.service --no-pager
journalctl --user -u projectbrain-ges.service -n 60 --no-pager
```

> **2 cờ Uvicorn BẮT BUỘC giữ nguyên:**
> - `--workers 1`: Bắt buộc để `FairConcurrencyQueue`, RPM/TPM limiter và hàng đợi build job/SSE hoạt động chính xác trên 1 event loop duy nhất.
> - `--no-access-log`: Chống ghi rò rỉ `Authorization: Bearer ...` hoặc query `?token=...` vào `journald`.
>
> *(Nếu triển khai dưới tài khoản hệ thống `/opt/projectbrain-ges` bằng quyền `root`, dùng trực tiếp file gốc [`deploy/ges/projectbrain-ges.service`](../../deploy/ges/projectbrain-ges.service) tại `/etc/systemd/system/projectbrain-ges.service`.)*

---

### Bước 6: Cấu Hình Nginx Reverse Proxy Cho SSE & Upload Lớn

File mẫu chuẩn nằm tại [`deploy/ges/nginx-ges.conf`](../../deploy/ges/nginx-ges.conf). Để hỗ trợ đầy đủ cả **Unified Document Build SSE (`/sources/doc-build/*`)** và **Translation Studio SSE (`/translate/*`)** bên cạnh Gateway/MCP/Graph/Workflows, hãy cài đặt cấu hình dưới đây vào `/etc/nginx/conf.d/projectbrain-ges.conf`.

> **Lưu ý quan trọng về Nginx:**
> 1. Trong Nginx, hễ một block `location` khai báo bất kỳ lệnh `proxy_set_header` nào, nó sẽ **xóa toàn bộ `proxy_set_header` kế thừa từ cấp `server`**. Do đó mỗi block `location` phải lặp lại đầy đủ 9 lệnh xóa header giả mạo (INV-11).
> 2. Log `ges_no_query` dùng `$uri` (không dùng `$request_uri`) để query string `?token=...` bị từ chối không bao giờ ghi xuống đĩa.
> 3. `client_max_body_size 64M;` phải lớn hơn `PB_MAX_UPLOAD_MB` (`50M`) để chứa overhead `multipart/form-data`.

```nginx
# /etc/nginx/conf.d/projectbrain-ges.conf
# Thay <SERVER_IP> và <ODC_VLAN_CIDR> (vd: 192.168.80.0/24) trước khi reload.

log_format ges_no_query '$remote_addr - $remote_user [$time_local] '
                        '"$request_method $uri $server_protocol" '
                        '$status $body_bytes_sent $request_time';

upstream projectbrain_ges_backend {
    server 127.0.0.1:8090;
    keepalive 16;
}

server {
    listen <SERVER_IP>:8090;
    server_name <SERVER_IP>;

    # Khuyến nghị bật TLS nội bộ cho production (bỏ comment khi có Enterprise CA cert):
    # listen <SERVER_IP>:8090 ssl;
    # http2 on;
    # ssl_certificate     /etc/ssl/ges/projectbrain-ges.crt;
    # ssl_certificate_key /etc/ssl/ges/projectbrain-ges.key;
    # ssl_protocols       TLSv1.2 TLSv1.3;
    # ssl_ciphers         HIGH:!aNULL:!MD5;
    # ssl_prefer_server_ciphers on;

    server_tokens off;
    client_max_body_size 64M;

    # Chỉ cho phép VLAN ODC nội bộ & loopback
    allow 192.168.80.0/24;
    allow 127.0.0.1;
    deny all;

    access_log /var/log/nginx/projectbrain-ges.access.log ges_no_query;
    error_log  /var/log/nginx/projectbrain-ges.error.log warn;

    proxy_hide_header Server;
    proxy_hide_header Via;
    proxy_hide_header X-Powered-By;

    # --- SSE / Streaming Routes sẵn có (Gateway, MCP, PM, Live Graph, Workflows) ---
    location ~ ^/(v1/chat/completions|mcp-http|mcp|pm/|graphify/|workflows/) {
        proxy_pass http://projectbrain_ges_backend;
        proxy_http_version 1.1;

        access_log /var/log/nginx/projectbrain-ges.access.log ges_no_query;

        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header Connection "";

        # Xóa toàn bộ client identity header có thể bị giả mạo (INV-11)
        proxy_set_header X-User-Id "";
        proxy_set_header X-User-Email "";
        proxy_set_header X-Team-Id "";
        proxy_set_header X-Auth-User "";
        proxy_set_header X-LiteLLM-User-Id "";
        proxy_set_header X-LiteLLM-Team-Id "";
        proxy_set_header X-Forwarded-User "";
        proxy_set_header X-PB-User "";
        proxy_set_header X-PB-Role "";

        proxy_buffering off;
        proxy_cache off;
        proxy_request_buffering off;
        chunked_transfer_encoding on;
        proxy_read_timeout 3600s;
        proxy_send_timeout 3600s;
    }

    # --- SSE / Streaming Route KHUYẾN NGHỊ BỔ SUNG: Unified Document Build (/sources/doc-build/*) ---
    location /sources/ {
        proxy_pass http://projectbrain_ges_backend;
        proxy_http_version 1.1;

        access_log /var/log/nginx/projectbrain-ges.access.log ges_no_query;

        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header Connection "";

        # Xóa toàn bộ client identity header có thể bị giả mạo (INV-11)
        proxy_set_header X-User-Id "";
        proxy_set_header X-User-Email "";
        proxy_set_header X-Team-Id "";
        proxy_set_header X-Auth-User "";
        proxy_set_header X-LiteLLM-User-Id "";
        proxy_set_header X-LiteLLM-Team-Id "";
        proxy_set_header X-Forwarded-User "";
        proxy_set_header X-PB-User "";
        proxy_set_header X-PB-Role "";

        # Bắt buộc cho doc-build SSE chạy dài & upload file lớn
        proxy_buffering off;
        proxy_cache off;
        proxy_request_buffering off;
        chunked_transfer_encoding on;
        proxy_read_timeout 3600s;
        proxy_send_timeout 3600s;
    }

    # --- SSE / Streaming Route KHUYẾN NGHỊ BỔ SUNG: Translation Studio (/translate/*) ---
    location /translate/ {
        proxy_pass http://projectbrain_ges_backend;
        proxy_http_version 1.1;

        access_log /var/log/nginx/projectbrain-ges.access.log ges_no_query;

        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header Connection "";

        # Xóa toàn bộ client identity header có thể bị giả mạo (INV-11)
        proxy_set_header X-User-Id "";
        proxy_set_header X-User-Email "";
        proxy_set_header X-Team-Id "";
        proxy_set_header X-Auth-User "";
        proxy_set_header X-LiteLLM-User-Id "";
        proxy_set_header X-LiteLLM-Team-Id "";
        proxy_set_header X-Forwarded-User "";
        proxy_set_header X-PB-User "";
        proxy_set_header X-PB-Role "";

        # Bắt buộc cho luồng dịch thuật SSE theo chunk & tải về bản dịch Office/PDF
        proxy_buffering off;
        proxy_cache off;
        proxy_request_buffering off;
        chunked_transfer_encoding on;
        proxy_read_timeout 3600s;
        proxy_send_timeout 3600s;
    }

    # --- WebSocket Route: Windows pb_runner Hub ---
    location = /ws/clients/connect {
        proxy_pass http://projectbrain_ges_backend;
        proxy_http_version 1.1;

        access_log /var/log/nginx/projectbrain-ges.access.log ges_no_query;

        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";

        proxy_set_header X-User-Id "";
        proxy_set_header X-User-Email "";
        proxy_set_header X-Team-Id "";
        proxy_set_header X-Auth-User "";
        proxy_set_header X-LiteLLM-User-Id "";
        proxy_set_header X-LiteLLM-Team-Id "";
        proxy_set_header X-Forwarded-User "";
        proxy_set_header X-PB-User "";
        proxy_set_header X-PB-Role "";

        proxy_buffering off;
        proxy_cache off;
        proxy_read_timeout 3600s;
        proxy_send_timeout 3600s;
    }

    # --- Mặc định: REST API, Template Hub, QC Compare, SPA ---
    location / {
        proxy_pass http://projectbrain_ges_backend;
        proxy_http_version 1.1;

        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header Connection "";

        proxy_set_header X-User-Id "";
        proxy_set_header X-User-Email "";
        proxy_set_header X-Team-Id "";
        proxy_set_header X-Auth-User "";
        proxy_set_header X-LiteLLM-User-Id "";
        proxy_set_header X-LiteLLM-Team-Id "";
        proxy_set_header X-Forwarded-User "";
        proxy_set_header X-PB-User "";
        proxy_set_header X-PB-Role "";

        proxy_buffering off;
        proxy_cache off;
        proxy_read_timeout 300s;
        proxy_send_timeout 300s;
    }
}
```

Kiểm tra cú pháp và reload Nginx:

```bash
sudo nginx -t && sudo systemctl reload nginx
```

---

### Bước 7: Xác Minh Sau Cài Mới & Bảo Mật Tài Khoản Admin Lần Đầu

#### 7.1. Kiểm tra `/health` và `/openapi.json`

```bash
BASE="http://127.0.0.1:8090"

curl -sf "$BASE/health" && echo ""
curl -sf "$BASE/openapi.json" | python3 -c "import sys,json; d=json.load(sys.stdin); print('OpenAPI OK | paths:', len(d.get('paths', {})))"
```

#### 7.2. Kiểm tra đủ **21 Migrations** & **14 Builtin Templates** trong PostgreSQL 16

```bash
PGPASSWORD='<STRONG_PG_PASSWORD>' psql -h 127.0.0.1 -p 5432 -U postgres -d projectbrain_ges <<'SQL'
-- 1. Kiểm tra đủ 21 file migration (001..021)
SELECT COUNT(*) AS migration_count, MAX(name) AS latest_migration FROM _migrations;
SELECT name FROM _migrations ORDER BY name;

-- 2. Kiểm tra đủ 14 builtin document templates (từ migration 014) & cột Template Hub mới (migration 021)
SELECT COUNT(*) AS builtin_template_count FROM document_templates WHERE is_builtin = 1;
SELECT column_name FROM information_schema.columns
 WHERE table_name = 'document_templates'
   AND column_name IN ('format_type','category','file_storage_key','file_sha256','schema_json','is_active','version')
 ORDER BY column_name;

-- 3. Kiểm tra các bảng mới của Migration 020
SELECT table_name FROM information_schema.tables
 WHERE table_schema = 'public'
   AND table_name IN ('project_memberships','project_doc_build_targets','doc_build_jobs')
 ORDER BY table_name;
SQL
```

Kết quả mong đợi:
- `migration_count` = **`21`**, `latest_migration` = **`021_qc_compare_translation_templates.sql`**.
- `builtin_template_count` = **`14`**.
- Đủ các cột Template Hub trên `document_templates` và 3 bảng mới của Migration 020.

#### 7.3. Đăng nhập `admin` lần đầu, đổi mật khẩu & xoay vòng token mặc định (`pb_tok_admin`)

```bash
BASE="http://<SERVER_IP>:8090"

# 1. Đăng nhập với mật khẩu seed ban đầu
curl -sf -c /tmp/pb_init.jar -X POST "$BASE/auth/login" \
  -H 'Content-Type: application/json' \
  -d '{"identifier":"admin","password":"<INITIAL_ADMIN_PASSWORD>"}' && echo ""

# 2. Đổi sang mật khẩu mạnh ngay lập tức
curl -sf -b /tmp/pb_init.jar -X POST "$BASE/auth/change-password" \
  -H 'Content-Type: application/json' \
  -d '{"current_password":"<INITIAL_ADMIN_PASSWORD>","new_password":"<STRONG_ADMIN_PASSWORD>"}' && echo ""

# 3. Xoay vòng Personal Access Token (PAT) mặc định của admin
curl -sf -b /tmp/pb_init.jar -X POST "$BASE/auth/accounts/admin/rotate-token" && echo ""

# 4. Xóa cookie tạm
rm -f /tmp/pb_init.jar
```

> Lưu lại `token` mới vừa in ra vào trình quản lý bí mật. Không dùng lại `pb_tok_admin` trên môi trường production.

---

## 3. Phần B — Quy trình Cập nhật Phiên bản Mới (Zero-Drama Version Upgrade Playbook)

Thực hiện **đúng thứ tự 5 bước** dưới đây cho mọi lần nâng cấp production để đảm bảo **không mất dữ liệu** và **rollback trong < 2 phút** nếu cần.

### Bước 1 (Bắt buộc) — Sao Lưu Toàn Diện Trước Khi Nâng Cấp

```bash
cd /path/to/Project-Brain

# 1. Tạo thư mục snapshot theo timestamp và ghi lại commit SHA hiện tại
TS="$(date +%Y%m%d_%H%M%S)"
BACKUP_DIR="$HOME/pb-backups/pre_upgrade_${TS}"
mkdir -p "$BACKUP_DIR/db" "$BACKUP_DIR/blobs"

git rev-parse HEAD | tee /tmp/pb_pre_upgrade_sha.txt "$BACKUP_DIR/pre_upgrade_sha.txt"
```

#### 1A. Nếu dùng PostgreSQL 16 (Master DB + toàn bộ Tenant DBs `pb_ges_proj_*`)

```bash
# Nạp biến kết nối từ .env.ges (không in mật khẩu ra stdout)
set -a && source .env.ges && set +a
export PGPASSWORD="$OM_PG_PASSWORD"

# Backup Master DB (custom format nén -Fc hỗ trợ pg_restore nhanh & chọn lọc)
pg_dump -h "${OM_PG_HOST:-127.0.0.1}" -p "${OM_PG_PORT:-5432}" -U "${OM_PG_USER:-postgres}" \
  -d "${OM_PG_DB:-projectbrain_ges}" -Fc \
  -f "$BACKUP_DIR/db/${OM_PG_DB:-projectbrain_ges}.dump"

# Tự động phát hiện và backup TOÀN BỘ Tenant DBs có tiền tố PB_PROJECT_DB_PREFIX (pb_ges_proj_*)
PREFIX="${PB_PROJECT_DB_PREFIX:-pb_ges_proj_}"
TENANT_DBS=$(psql -h "${OM_PG_HOST:-127.0.0.1}" -p "${OM_PG_PORT:-5432}" -U "${OM_PG_USER:-postgres}" \
  -d postgres -Atc "SELECT datname FROM pg_database WHERE datname LIKE '${PREFIX}%' AND datistemplate = false ORDER BY datname;")

for TDB in $TENANT_DBS; do
  echo "Backing up tenant DB: $TDB ..."
  pg_dump -h "${OM_PG_HOST:-127.0.0.1}" -p "${OM_PG_PORT:-5432}" -U "${OM_PG_USER:-postgres}" \
    -d "$TDB" -Fc -f "$BACKUP_DIR/db/${TDB}.dump"
done
unset PGPASSWORD

ls -lh "$BACKUP_DIR/db/"
```

#### 1B. Nếu dùng SQLite (Dev / Single-Node)

```bash
# Dùng lệnh `.backup` an toàn khi WAL đang bật (tránh copy thô file đang ghi)
SQLITE_DB="${PB_DB_PATH:-projectbrain.db}"
sqlite3 "$SQLITE_DB" ".backup '$BACKUP_DIR/db/$(basename "$SQLITE_DB").bak'"
ls -lh "$BACKUP_DIR/db/"
```

#### 1C. Sao lưu `.env.ges` và toàn bộ thư mục Blob (`PB_TEMPLATES_DIR`, `PB_TRANSLATION_ARTIFACTS_DIR`, `PB_WF_ARTIFACTS_ROOT`)

```bash
cp -p .env.ges "$BACKUP_DIR/env.ges.bak"
chmod 600 "$BACKUP_DIR/env.ges.bak"

# Sao lưu thư mục blob (chỉ nén các thư mục đang tồn tại)
for DIR in \
  "${PB_TEMPLATES_DIR:-.projectbrain/template_blobs}" \
  "${PB_TRANSLATION_ARTIFACTS_DIR:-.projectbrain/translation_blobs}" \
  "${PB_WF_ARTIFACTS_ROOT:-./data/workflow_artifacts}"; do
  if [ -d "$DIR" ]; then
    NAME="$(basename "$DIR")"
    tar -czf "$BACKUP_DIR/blobs/${NAME}.tar.gz" -C "$(dirname "$DIR")" "$NAME"
  fi
done

ls -lh "$BACKUP_DIR" "$BACKUP_DIR/blobs"
```

---

### Bước 2 — Kéo Mã Nguồn Phiên Bản Mới

```bash
cd /path/to/Project-Brain

# Kiểm tra working tree sạch (không có chỉnh sửa chưa commit trên production)
git status --short

# Kéo bản mới fast-forward only (từ chối merge tạo commit ngoài ý muốn)
OLD_SHA="$(cat /tmp/pb_pre_upgrade_sha.txt)"
git fetch origin --tags
git checkout main
git pull --ff-only origin main

# Xem tóm tắt các thay đổi giữa bản cũ và bản mới (chú ý migrations, pyproject.toml, .env.ges.example)
git log --oneline "${OLD_SHA}..HEAD"
git diff --stat "${OLD_SHA}..HEAD" -- pyproject.toml uv.lock .env.example deploy/ges/ src/projectbrain/migrations/
```

---

### Bước 3 — Đồng Bộ Thư Viện & Đối Chiếu Biến Môi Trường `.env.ges`

```bash
cd /path/to/Project-Brain
OLD_SHA="$(cat /tmp/pb_pre_upgrade_sha.txt)"

# Nếu pyproject.toml hoặc uv.lock thay đổi -> đồng bộ đầy đủ dependencies:
if ! git diff --quiet "${OLD_SHA}..HEAD" -- pyproject.toml uv.lock; then
  echo "Phát hiện thay đổi dependencies -> đồng bộ đầy đủ..."
  if command -v uv >/dev/null 2>&1; then
    uv sync --frozen
  else
    .venv/bin/pip install -e .
  fi
else
  # Nếu chỉ đổi mã nguồn Python -> cài lại metadata nhanh, không tải mạng
  .venv/bin/pip install -e . --no-deps
fi
```

**Đối chiếu các biến môi trường mới** có thể được bổ sung trong bản cập nhật:

```bash
# Liệt kê các biến mới xuất hiện trong deploy/ges/.env.ges.example và .env.example
git diff "${OLD_SHA}..HEAD" -- deploy/ges/.env.ges.example .env.example

# Kiểm tra nhanh các khóa quan trọng đã có mặt trong .env.ges
grep -E '^(PB_PROJECT_WORKSPACE_ROOT|PB_TEMPLATES_DIR|PB_TRANSLATION_ARTIFACTS_DIR|PB_REQUIRE_REST_AUTH|PB_MAX_UPLOAD_MB|PB_TRANSLATE_MAX_MB|PB_TEMPLATE_MAX_MB|PB_COMPARE_MAX_MB)=' .env.ges || true
```

*(Nếu bản mới thêm route SSE mới hoặc thay đổi giới hạn upload, đối chiếu thêm `git diff "${OLD_SHA}..HEAD" -- deploy/ges/nginx-ges.conf` và chạy `sudo nginx -t && sudo systemctl reload nginx`.)*

---

### Bước 4 — Cơ Chế Migration Idempotent & Restart Dịch Vụ

#### Hiểu rõ cơ chế Auto-Migration khi Server khởi động

Project-Brain sử dụng cơ chế nâng cấp schema **hoàn toàn idempotent** cho cả SQLite 3 và PostgreSQL 16 mỗi khi `create_app()` khởi động:

1. **SQL Migrations (`001_initial.sql` → `021_qc_compare_translation_templates.sql`+):** `db.run_migrations()` kiểm tra bảng `_migrations`, chỉ chạy các file chưa ghi nhận và tự động tạo các bảng mới (`project_memberships`, `project_doc_build_targets`, `doc_build_jobs`, `qc_testcase_sets`, `qc_testcase_comparisons`, `translation_glossary`, `translation_jobs`).
2. **Idempotent Column Auto-Upgrade (Python):** Vì SQLite 3 không có `ALTER TABLE ... ADD COLUMN IF NOT EXISTS`, `tenant_manager` tự động kiểm tra và bổ sung an toàn các cột còn thiếu trên cả SQLite và PostgreSQL 16:
   - **`master_projects`** (7 cột): `parent_program`, `workspace_root_id`, `workspace_rel_path`, `source_rel_path`, `docs_rel_path`, `strict_fixed_doc_folders`, `sync_uploads_to_disk`.
   - **`master_project_sources`** (7 cột): `workspace_root_id`, `workspace_rel_path`, `default_mode`, `auto_split_docs`, `auto_link_sources`, `last_job_id`, `last_built_at`.
   - **`document_templates`** (13 cột Template Hub): `format_type`, `category`, `original_filename`, `file_storage_key`, `file_sha256`, `file_size_bytes`, `schema_json`, `sample_preview_md`, `is_default`, `is_active`, `version`, `tags_json`, `updated_by`.
3. **Gateway & Role Sync:** `ensure_gateway_schema()` và `seed_default_roles()` tự bổ sung các cột telemetry mới mà **không** ghi đè cấu hình đã tùy chỉnh của Admin.

#### Khởi động lại dịch vụ và giám sát log khởi động

```bash
# Restart duy nhất instance GES :8090 (không chạm instance :8080 nếu có)
systemctl --user restart projectbrain-ges.service

# Theo dõi log thời gian thực (Ctrl+C để thoát khi thấy "Application startup complete.")
journalctl --user -u projectbrain-ges.service -n 80 -f
```

---

### Bước 5 — Checklist Kiểm Định Sau Nâng Cấp (Post-Upgrade Verification)

Chạy toàn bộ 4 nhóm kiểm tra sau đây trước khi thông báo hoàn tất bảo trì:

#### 5.1. Kiểm tra Health & OpenAPI

```bash
BASE="http://127.0.0.1:8090"

curl -sf "$BASE/health" && echo "  <-- /health 200 OK"
curl -sf "$BASE/openapi.json" | python3 -c "import sys,json; d=json.load(sys.stdin); print('OpenAPI OK | version:', d.get('info',{}).get('version'), '| paths:', len(d.get('paths',{})))"
```

#### 5.2. Kiểm tra `_migrations` & Cột Mới trong PostgreSQL 16 (`psql`)

```bash
set -a && source .env.ges && set +a
PGPASSWORD="$OM_PG_PASSWORD" psql -h "${OM_PG_HOST:-127.0.0.1}" -p "${OM_PG_PORT:-5432}" \
  -U "${OM_PG_USER:-postgres}" -d "${OM_PG_DB:-projectbrain_ges}" <<'SQL'
SELECT COUNT(*) AS total_migrations, MAX(name) AS latest_migration FROM _migrations;

-- Xác nhận 7 cột mới trên master_projects (Migration 020)
SELECT column_name FROM information_schema.columns
 WHERE table_name = 'master_projects'
   AND column_name IN ('parent_program','workspace_root_id','workspace_rel_path','source_rel_path','docs_rel_path','strict_fixed_doc_folders','sync_uploads_to_disk')
 ORDER BY column_name;

-- Xác nhận 13 cột mới trên document_templates (Migration 021)
SELECT COUNT(*) AS template_hub_new_cols FROM information_schema.columns
 WHERE table_name = 'document_templates'
   AND column_name IN ('format_type','category','original_filename','file_storage_key','file_sha256','file_size_bytes','schema_json','sample_preview_md','is_default','is_active','version','tags_json','updated_by');

-- Xác nhận đủ 14 builtin templates
SELECT COUNT(*) AS builtin_templates FROM document_templates WHERE is_builtin = 1;
SQL
```

#### 5.3. Kiểm tra Fail-Closed `401 Unauthorized` (khi `PB_REQUIRE_REST_AUTH=true`)

Tất cả các endpoint nhạy cảm dưới đây **phải trả đúng `401`** khi gọi không có Bearer token hoặc session cookie:

```bash
BASE="http://127.0.0.1:8090"
for EP in /templates /translate/jobs /qa/comparisons /qa/generation-rules; do
  CODE=$(curl -s -o /dev/null -w '%{http_code}' "$BASE$EP")
  echo "$EP -> HTTP $CODE"
  [ "$CODE" = "401" ] || { echo "LỖI BẢO MẬT: $EP phải trả 401 nhưng nhận $CODE!"; exit 1; }
done
echo "Tất cả kiểm tra Fail-Closed 401 đều ĐẠT."
```

#### 5.4. Chạy Smoke Pytest Xác Nhận Không Lỗi Hồi Quy

Chạy bộ test hồi quy cốt lõi (sử dụng DB tạm độc lập của pytest, không đụng dữ liệu production):

```bash
cd /path/to/Project-Brain

.venv/bin/pytest -q \
  tests/test_qc_compare.py \
  tests/test_translator_studio.py \
  tests/test_template_hub.py \
  tests/test_qc_boundary_and_stress.py \
  tests/test_ges_ui_cleanup.py
```

---

## 4. Phần C — Quy trình Rollback Khẩn Cấp

Nếu bản cập nhật gặp sự cố nghiêm trọng sau Bước 4/5, thực hiện ngay quy trình khôi phục dưới đây:

### Bước 1: Dừng Dịch Vụ

```bash
systemctl --user stop projectbrain-ges.service
systemctl --user status projectbrain-ges.service --no-pager || true
```

### Bước 2: Đưa Mã Nguồn & `.venv` Về Đúng Commit Trước Nâng Cấp

```bash
cd /path/to/Project-Brain

ROLLBACK_SHA="$(cat /tmp/pb_pre_upgrade_sha.txt)"
echo "Rolling back to commit: $ROLLBACK_SHA"
git checkout "$ROLLBACK_SHA"

# Đồng bộ lại dependencies tương ứng commit cũ
if command -v uv >/dev/null 2>&1; then
  uv sync --frozen
else
  .venv/bin/pip install -e .
fi
```

### Bước 3: Khôi Phục Cơ Sở Dữ Liệu & File Cấu Hình (Nếu Có Thay Đổi Schema Không Tương Thích)

> **Lưu ý:** Nếu bản cập nhật chỉ thêm bảng/cột mang tính cộng thêm (additive), nhiều trường hợp không cần restore DB. Tuy nhiên nếu đã có ghi dữ liệu lỗi hoặc migration không tương thích ngược, hãy khôi phục đầy đủ từ thư mục `$BACKUP_DIR` đã tạo ở Phần B — Bước 1.

#### 3A. Khôi phục PostgreSQL 16 (`pg_restore`)

```bash
BACKUP_DIR="$HOME/pb-backups/pre_upgrade_<YYYYMMDD_HHMMSS>"   # <-- Thay đúng timestamp backup
cp -p "$BACKUP_DIR/env.ges.bak" .env.ges
chmod 600 .env.ges

set -a && source .env.ges && set +a
export PGPASSWORD="$OM_PG_PASSWORD"
PG_HOST="${OM_PG_HOST:-127.0.0.1}"
PG_PORT="${OM_PG_PORT:-5432}"
PG_USER="${OM_PG_USER:-postgres}"

# 1. Khôi phục Master DB (clean & recreate sạch các object trong DB)
pg_restore -h "$PG_HOST" -p "$PG_PORT" -U "$PG_USER" \
  -d "${OM_PG_DB:-projectbrain_ges}" --clean --if-exists --no-owner \
  "$BACKUP_DIR/db/${OM_PG_DB:-projectbrain_ges}.dump"

# 2. Khôi phục từng Tenant DB (pb_ges_proj_*)
for DUMP in "$BACKUP_DIR"/db/${PB_PROJECT_DB_PREFIX:-pb_ges_proj_}*.dump; do
  [ -f "$DUMP" ] || continue
  TDB="$(basename "$DUMP" .dump)"
  echo "Restoring tenant DB: $TDB ..."
  pg_restore -h "$PG_HOST" -p "$PG_PORT" -U "$PG_USER" \
    -d "$TDB" --clean --if-exists --no-owner "$DUMP"
done
unset PGPASSWORD
```

#### 3B. Khôi phục SQLite (nếu dùng SQLite)

```bash
BACKUP_DIR="$HOME/pb-backups/pre_upgrade_<YYYYMMDD_HHMMSS>"
SQLITE_DB="${PB_DB_PATH:-projectbrain.db}"
rm -f "${SQLITE_DB}-wal" "${SQLITE_DB}-shm"
cp -p "$BACKUP_DIR/db/$(basename "$SQLITE_DB").bak" "$SQLITE_DB"
```

### Bước 4: Khởi Động Lại Dịch Vụ & Xác Minh `/health`

```bash
systemctl --user start projectbrain-ges.service
journalctl --user -u projectbrain-ges.service -n 40 --no-pager

curl -sf http://127.0.0.1:8090/health && echo " -> Rollback thành công!"
```

---

## 5. Phần D — Xử lý Sự cố Thường Gặp (Troubleshooting FAQ)

### 5.1. Lỗi không kết nối được PostgreSQL `:5432` sau khi Reboot máy chủ

- **Triệu chứng:** `journalctl --user -u projectbrain-ges.service` báo `psycopg2.OperationalError: connection to server at "127.0.0.1", port 5432 failed: Connection refused` ngay sau khi Ubuntu khởi động lại.
- **Nguyên nhân:** Service `projectbrain-ges.service` (đặc biệt ở chế độ `systemd --user`) khởi chạy sớm hơn container Docker PostgreSQL hoặc `postgresql.service` vài giây.
- **Cách khắc phục:**
  1. Đảm bảo trong file unit có đủ:
     ```ini
     [Unit]
     After=network-online.target postgresql.service
     Wants=network-online.target

     [Service]
     Restart=on-failure
     RestartSec=5
     StartLimitIntervalSec=120
     StartLimitBurst=10
     ```
  2. Nếu chạy PG bằng Docker, đảm bảo container có `--restart unless-stopped`:
     ```bash
     docker update --restart unless-stopped pg16-projectbrain
     ```
  3. Reload unit và kiểm tra lại:
     ```bash
     systemctl --user daemon-reload && systemctl --user restart projectbrain-ges.service
     ss -tlnp | grep 5432
     ```

---

### 5.2. Xung đột cổng `:8090` vs `:8080` (hoặc Nginx tranh cổng với Uvicorn)

- **Triệu chứng:** `ERROR: [Errno 98] error while attempting to bind on address ('0.0.0.0', 8090): address already in use`.
- **Nguyên nhân:**
  1. Có một tiến trình cũ đang chiếm `:8090`, HOẶC
  2. Nginx đang `listen <SERVER_IP>:8090;` trong khi Uvicorn lại bind `--host 0.0.0.0 --port 8090` (trùng địa chỉ wildcard).
- **Cách khắc phục:**
  ```bash
  # Tìm chính xác tiến trình đang giữ cổng 8090 và 8080
  sudo ss -tlnp | grep -E ':(8080|8090)\b'
  ```
  - Nếu dùng Nginx ở trước: **bắt buộc** đổi cờ Uvicorn sang `--host 127.0.0.1 --port 8090` và giữ Nginx `listen <SERVER_IP>:8090;`.
  - Nếu chạy trực tiếp không có Nginx: tắt site Nginx đang chiếm `:8090` hoặc đổi cổng Nginx sang `:8443` / `:443`.
  - Luôn giữ instance cũ trên `:8080` (`projectbrain` / `pb_proj_*`) tách biệt hoàn toàn với `:8090` (`projectbrain_ges` / `pb_ges_proj_*`).

---

### 5.3. Luồng SSE bị ngắt sau đúng 60 giây khi đi qua Nginx

- **Triệu chứng:** Quá trình Build Document (`/sources/doc-build/*`), Build Live Graph (`/graphify/*`), Dịch tài liệu lớn (`/translate/*`) hoặc Chat Completion (`/v1/chat/completions`) đang chạy bình thường nhưng trình duyệt báo rớt kết nối SSE sau đúng `60s` (`504 Gateway Time-out` hoặc `net::ERR_INCOMPLETE_CHUNKED_ENCODING`).
- **Nguyên nhân:** Nginx mặc định bật `proxy_buffering on;` và `proxy_read_timeout 60s;`, đồng thời route `/sources/` hoặc `/translate/` chưa có block SSE riêng nên rơi vào mặc định.
- **Cách khắc phục:**
  Đảm bảo block Nginx cho `/sources/`, `/translate/`, `/graphify/`, `/workflows/`, `/pm/`, `/mcp`, `/mcp-http`, `/v1/chat/completions` có đủ 5 chỉ thị sau:
  ```nginx
  proxy_http_version 1.1;
  proxy_set_header Connection "";
  proxy_buffering off;
  proxy_cache off;
  proxy_request_buffering off;
  proxy_read_timeout 3600s;
  proxy_send_timeout 3600s;
  ```
  Kiểm tra lại bằng: `sudo nginx -T | grep -n -A 15 -E 'sources/|translate/|graphify/'` rồi `sudo nginx -t && sudo systemctl reload nginx`.

---

### 5.4. Lỗi `413 Request Entity Too Large` khi upload `.docx` / `.xlsx` / `.zip`

- **Triệu chứng:** Upload file tài liệu/template/so sánh QC lớn hơn 1 MB (mặc định của Nginx) hoặc lớn hơn ngưỡng cấu hình trả về HTTP `413` từ Nginx hoặc từ FastAPI.
- **Nguyên nhân:** Giới hạn bị chặn ở 1 trong 2 tầng:
  1. **Tầng Nginx:** `client_max_body_size` mặc định chỉ `1M` nếu chưa khai báo.
  2. **Tầng Ứng dụng (`.env.ges`):** Các biến `PB_*_MAX_MB` áp trần riêng theo tính năng:
     - `PB_MAX_UPLOAD_MB` (mặc định `50` MB — trần toàn cục cho `/sources/upload`, `/codegraph/upload-db`)
     - `PB_TRANSLATE_MAX_MB` (mặc định `25` MB — Translation Studio)
     - `PB_TEMPLATE_MAX_MB` (mặc định `15` MB — Template Hub)
     - `PB_COMPARE_MAX_MB` (mặc định `15` MB — QC Multi-Member Compare)
     - `PB_MAX_IMPORT_TOTAL_MB` (mặc định `100` MB — tổng dung lượng 1 đợt doc build)
- **Cách khắc phục:**
  1. Đặt `client_max_body_size 64M;` (hoặc cao hơn `PB_MAX_UPLOAD_MB` ít nhất `20%` để tính overhead multipart) trong block `server {}` của Nginx và `sudo nginx -t && sudo systemctl reload nginx`.
  2. Tăng biến `PB_*_MAX_MB` tương ứng trong `.env.ges` rồi `systemctl --user restart projectbrain-ges.service`.

---

### 5.5. Lỗi `ProjectWorkspaceNotBoundError` hoặc `503 workspace_root_unconfigured`

- **Triệu chứng:**
  - Gọi API duyệt/build tài liệu hoặc graph trả về `503 workspace_root_unconfigured`, HOẶC
  - Log ứng dụng báo `ProjectWorkspaceNotBoundError` khi chạy Doc Build / Upload đồng bộ đĩa cho một dự án.
- **Nguyên nhân:**
  1. Ở chế độ `PB_SERVER_MODE=dedicated_project`, hệ thống áp dụng nguyên tắc **fail-closed (không bao giờ fallback về `cwd`)**: `PB_PROJECT_WORKSPACE_ROOT` đang để trống, là đường dẫn tương đối, chưa tồn tại trên đĩa hoặc user chạy service không có quyền đọc/ghi.
  2. Hoặc dự án (`master_projects`) chưa được gán `workspace_rel_path` hợp lệ nằm bên trong `PB_PROJECT_WORKSPACE_ROOT` (hoặc thư mục con của dự án chưa tồn tại/bị sai quyền).
- **Cách khắc phục & Kiểm tra quyền thư mục:**
  ```bash
  # 1. Kiểm tra giá trị PB_PROJECT_WORKSPACE_ROOT trong .env.ges
  grep -E '^(PB_SERVER_MODE|PB_PROJECT_WORKSPACE_ROOT|PB_EXTRA_WORKSPACE_ROOTS)=' .env.ges

  # 2. Kiểm tra đường dẫn tuyệt đối tồn tại & quyền truy cập của đúng user chạy service
  WS_ROOT="$(grep '^PB_PROJECT_WORKSPACE_ROOT=' .env.ges | cut -d= -f2-)"
  namei -l "$WS_ROOT"
  test -r "$WS_ROOT" -a -x "$WS_ROOT" && echo "Quyền đọc/duyệt OK" || echo "THIẾU QUYỀN TRUY CẬP!"

  # 3. Cấp quyền cho user chạy service nếu cần (ví dụ user hiện tại của systemd --user)
  sudo mkdir -p "$WS_ROOT"
  sudo chown -R "$USER:$USER" "$WS_ROOT"
  chmod 750 "$WS_ROOT"

  # 4. Restart service & kiểm tra workspace-roots API
  systemctl --user restart projectbrain-ges.service
  ```
  - Đối với `ProjectWorkspaceNotBoundError` trên từng dự án: vào **Web Console → Quản lý Dự án (Project Settings)** (hoặc cập nhật `workspace_rel_path` trong `master_projects`) để gắn thư mục tương đối hợp lệ bên trong `PB_PROJECT_WORKSPACE_ROOT` cho dự án đó.

---

### 5.6. Khôi phục mật khẩu Admin khi quên mật khẩu (Air-Gapped ODC)

Vì môi trường GES ODC hoạt động hoàn toàn nội bộ (**air-gapped**, không gửi email/SMS ra ngoài), việc khôi phục mật khẩu tài khoản `admin` (hoặc tài khoản bất kỳ) được thực hiện thông qua lệnh CLI nội bộ `projectbrain reset-password` trên máy chủ Ubuntu.

#### Cách 1 (Khuyến nghị — Dùng mã khôi phục một lần trên màn hình `/login`)

Sinh mã khôi phục tạm thời có thời hạn ngay trên máy chủ (thay `--username` nếu cần khôi phục tài khoản khác):

```bash
cd /path/to/Project-Brain
.venv/bin/projectbrain reset-password --username admin --generate-recovery-code --env-file .env.ges
```

*(Tùy chọn: thêm `--ttl-minutes <5..60>` để điều chỉnh thời hạn hiệu lực của mã; mặc định là `15` phút.)*

Sau đó trên trình duyệt:
1. Mở trang **`/login`** của Project-Brain.
2. Bấm liên kết **Quên mật khẩu?**.
3. Nhập **tên tài khoản**, **mã khôi phục một lần** vừa in ra trên terminal và **mật khẩu mới**, rồi xác nhận để hoàn tất.

#### Cách 2 (Đặt lại trực tiếp trên terminal máy chủ)

Đặt lại mật khẩu trực tiếp qua lời nhắc ẩn trên SSH terminal (không cần mở giao diện `/login`):

```bash
cd /path/to/Project-Brain
.venv/bin/projectbrain reset-password --username admin --env-file .env.ges
```

*(Khi cần tự động hóa không tương tác qua script/vault nội bộ, có thể truyền mật khẩu qua stdin bằng cờ `--password-stdin` thay vì nhập tương tác.)*

#### Cơ chế bảo mật tích hợp

- **Lưu trữ băm SHA-256:** Mã khôi phục **không** lưu dạng văn bản thuần (plaintext) trong cơ sở dữ liệu — chỉ lưu giá trị băm **SHA-256**.
- **Hiệu lực ngắn & dùng 1 lần:** Mã có hiệu lực mặc định **15 phút** (cho phép cấu hình trong khoảng `5..60` phút) và tự vô hiệu hóa ngay sau lần sử dụng thành công đầu tiên (**single-use**).
- **Thu hồi phiên & mở khóa tự động:** Ngay khi mật khẩu mới được thiết lập thành công (bằng Cách 1 hoặc Cách 2), hệ thống tự động **hủy toàn bộ session cũ** đang đăng nhập và **mở khóa trạng thái lockout** (nếu tài khoản trước đó bị khóa do nhập sai mật khẩu nhiều lần).

---

## Tài Liệu Tham Khảo Liên Quan

- [`deploy/ges/README.md`](../../deploy/ges/README.md) — Chi tiết triển khai GES Option A (`:8090`), tinh chỉnh Gateway concurrency & cài đặt CodeVista CLI.
- [`deploy/ges/.env.ges.example`](../../deploy/ges/.env.ges.example) — Mẫu đầy đủ các biến môi trường GES ODC.
- [`deploy/ges/nginx-ges.conf`](../../deploy/ges/nginx-ges.conf) — Mẫu Nginx reverse proxy gốc cho GES.
- [`deploy/ges/projectbrain-ges.service`](../../deploy/ges/projectbrain-ges.service) — Mẫu systemd unit hardening gốc.
- [`pb_runner/README-windows.md`](../../pb_runner/README-windows.md) — Hướng dẫn cài đặt Windows Client Runner cho Dynamic Workflows.
