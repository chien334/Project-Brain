# GES ODC Local AI Gateway — Option A Parallel Deployment Kit (`:8090`)

> **Bilingual Operator Runbook (English / Tiếng Việt)**
> Parallel deployment side-by-side with the existing Project-Brain instance (`:8080`, Master DB `projectbrain`, tenant DBs `pb_proj_*`). Neither `:8080` nor its databases are modified.
> Triển khai song song Option A bên cạnh instance hiện hữu (`:8080`). Instance `:8080` và database `projectbrain` / `pb_proj_*` hoàn toàn không bị chạm tới.

---

## Kit Contents / Thành phần bộ triển khai

| File | Purpose / Mục đích |
| :--- | :--- |
| `.env.ges.example` | Option A environment template (`projectbrain_ges`, `pb_ges_proj_`, air-gap locks, placeholder secrets only) |
| `projectbrain-ges.service` | Hardened `systemd` unit (`--factory --workers 1 --no-access-log`, `ProtectSystem=strict`, plus `systemd --user` notes) |
| `nginx-ges.conf` | Optional internal TLS-ready reverse proxy (ODC LAN CIDR allowlist, SSE unbuffered routes, spoofable header stripping) |
| `pf-lmstudio.anchor` | macOS `pf` firewall anchor locking Mac Mini LM Studio TCP `:1234` strictly to `192.168.80.70` and `127.0.0.1` |

---

## 1. PostgreSQL Provisioning (`projectbrain_ges`) / Khởi tạo cơ sở dữ liệu

Run on Ubuntu `192.168.80.70` against the existing PostgreSQL 16 cluster (`127.0.0.1:5432`):
Chạy trên Ubuntu `192.168.80.70` đối với cụm PostgreSQL 16 hiện có:

```sql
CREATE DATABASE projectbrain_ges OWNER postgres;
\c projectbrain_ges
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
```

- Tenant DBs created by this instance automatically use prefix `pb_ges_proj_` (`PB_PROJECT_DB_PREFIX=pb_ges_proj_`), preventing collisions with existing `pb_proj_*` tenant DBs even if two instances reuse the same `project_id`.
- Migration `016_ges_odc_gateway_ecosystem.sql` and `ensure_gateway_schema()` execute automatically on first boot.
- *Lưu ý:* Không chạy lệnh gì trên database `projectbrain` cũ.

---

## 2. Environment Setup (`.env.ges`, `chmod 600`) / Cấu hình biến môi trường

```bash
# Option 1: System deployment under /opt/projectbrain-ges
sudo mkdir -p /opt/projectbrain-ges
sudo git clone <REPO_URL> /opt/projectbrain-ges/repo
cd /opt/projectbrain-ges/repo && sudo git checkout develop-ges
sudo uv venv /opt/projectbrain-ges/.venv
sudo uv pip install --python /opt/projectbrain-ges/.venv/bin/python -e /opt/projectbrain-ges/repo

sudo cp deploy/ges/.env.ges.example /opt/projectbrain-ges/.env.ges
sudo chmod 600 /opt/projectbrain-ges/.env.ges
sudo chown projectbrain:projectbrain /opt/projectbrain-ges/.env.ges  # adjust user if needed
```

Generate a unique 32-byte encryption key and replace **every** `<CHANGE_ME_...>` placeholder:
Tạo khóa mã hóa ngẫu nhiên 32 byte và thay thế **tất cả** placeholder `<CHANGE_ME_...>`:

```bash
openssl rand -hex 32
```

Required invariants in `.env.ges` / Các giá trị bắt buộc:
- `OM_PG_DB=projectbrain_ges`
- `PB_PROJECT_DB_PREFIX=pb_ges_proj_`
- `PB_PUBLIC_BASE_URL=http://192.168.80.70:8090` (switch to `https://...` if TLS is enabled in Nginx)
- `PB_PUBLIC_GATEWAY_URL=http://192.168.80.70:8090/v1`
- `PB_ODC_LOCAL_ONLY=true`
- `PB_ALLOW_REGISTRATION=false`
- `PB_REQUIRE_REST_AUTH=true`
- `PB_SECRET_KEY=<generated 64-hex string>`
- `OM_PG_PASSWORD=<strong PG password>`

> **Warning / Cảnh báo**: Do NOT place a `.env` file inside `/opt/projectbrain-ges/repo/.env` and NEVER commit `.env.ges`. `systemd` loads `/opt/projectbrain-ges/.env.ges` via `EnvironmentFile=`.

---

## 3. Launch `:8090` Alongside Existing `:8080` / Khởi chạy song song cổng `8090`

### 3A. System service (`/etc/systemd/system/`)

```bash
# Ensure the dedicated service account exists (skip if already created)
id -u projectbrain >/dev/null 2>&1 || sudo useradd --system --home /opt/projectbrain-ges --shell /usr/sbin/nologin projectbrain
sudo chown -R projectbrain:projectbrain /opt/projectbrain-ges

sudo cp deploy/ges/projectbrain-ges.service /etc/systemd/system/
sudo systemd-analyze verify /etc/systemd/system/projectbrain-ges.service
sudo systemctl daemon-reload
sudo systemctl enable --now projectbrain-ges
journalctl -u projectbrain-ges -n 50 --no-pager
```

### 3B. User service (`systemd --user`, direct from workspace repo)

To run directly from `/home/andrew/Documents/local-device/Project-Brain` without root:
Để chạy trực tiếp bằng `systemd --user` không cần quyền root:

1. Copy `.env.ges` to `/home/andrew/Documents/local-device/Project-Brain/.env.ges` (`chmod 600`).
2. Copy `deploy/ges/projectbrain-ges.service` to `~/.config/systemd/user/projectbrain-ges.service`.
3. Follow the `systemd --user` comment block inside `projectbrain-ges.service` (remove `User=` and `ProtectHome=read-only`, update `WorkingDirectory`, `EnvironmentFile`, `ExecStart`, `ReadWritePaths`, set `WantedBy=default.target`).
4. Start and persist across logouts:

```bash
systemctl --user daemon-reload
systemctl --user enable --now projectbrain-ges
loginctl enable-linger "$USER"
journalctl --user -u projectbrain-ges -n 50 --no-pager
```

### 3C. Optional Internal Nginx TLS Reverse Proxy (`nginx-ges.conf`)

When placing Nginx in front of uvicorn:
1. Change `--host 0.0.0.0` to `--host 127.0.0.1` in `projectbrain-ges.service` so LAN clients cannot bypass Nginx header stripping or CIDR limits.
2. Copy `deploy/ges/nginx-ges.conf` to `/etc/nginx/conf.d/projectbrain-ges.conf`.
3. Tighten `allow 192.168.80.0/24;` to your exact ODC VLAN CIDR, and optionally uncomment the `ssl_*` block with your internal LAN CA cert/key.
4. Keep `PB_TRUSTED_PROXIES=127.0.0.1` in `.env.ges`.
5. Validate and reload:

```bash
sudo nginx -t && sudo systemctl reload nginx
```

> **Note / Lưu ý**: Keep `--workers 1` (single event loop for exact `FairConcurrencyQueue` and RPM/TPM limiter state) and `--no-access-log` (prevents Bearer token leakage into logs).

---

## 4. Mac Mini M5 Pro LM Studio & `pf` Zero-Bypass Firewall / Cấu hình Mac Mini & tường lửa `pf`

### LM Studio Server Setup
1. Open **LM Studio → Developer / Local Server**.
2. Enable **Serve on Local Network** on TCP port **`1234`**.
3. Disable CORS (only Project-Brain `192.168.80.70` calls LM Studio).
4. Load the curated chat and embedding models and record the Mac Mini LAN IP (`<MAC_MINI_LAN_IP>`).

### macOS `pf` Anchor (`pf-lmstudio.anchor`)
Enforces the Zero-Bypass invariant (`INV-08` / `T-07`): **only** `192.168.80.70` and `127.0.0.1` may reach TCP `1234`.
Đảm bảo không máy dev nào truy cập trực tiếp vào LM Studio `:1234`.

```bash
# On Mac Mini M5 Pro:
sudo cp deploy/ges/pf-lmstudio.anchor /etc/pf.anchors/com.ges.lmstudio
```

Add these two lines to `/etc/pf.conf` **before** any broad default `pass` rules:

```pf
anchor "com.ges.lmstudio"
load anchor "com.ges.lmstudio" from "/etc/pf.anchors/com.ges.lmstudio"
```

Validate, load, and verify:

```bash
sudo pfctl -vnf /etc/pf.conf
sudo pfctl -f /etc/pf.conf
sudo pfctl -e   # skip if pf is already enabled
sudo pfctl -a com.ges.lmstudio -sr
```

Zero-Bypass verification / Kiểm chứng chặn bypass:
- From Ubuntu `192.168.80.70`: `curl -m 5 http://<MAC_MINI_LAN_IP>:1234/v1/models` → **HTTP 200**
- From any developer workstation: `curl -m 5 http://<MAC_MINI_LAN_IP>:1234/v1/models` → **timeout / dropped**

---

## 5. Day-0 Admin Bootstrap & Token Rotation / Khởi tạo Admin ngày đầu

> `PB_ODC_LOCAL_ONLY=true` rejects the default seed token (`pb_tok_admin`) on upstream, offboarding, and governance mutations (`T-16`). Rotate both the password and seed token immediately after first boot.
> Phải đổi mật khẩu `admin` và xoay vòng token mặc định `pb_tok_admin` ngay sau khi khởi động lần đầu.

```bash
# 1. Sign in as default admin (cookie jar stored in /tmp/ges.jar — delete after use!)
curl -s -c /tmp/ges.jar -X POST http://192.168.80.70:8090/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"identifier":"admin","password":"<CURRENT_PASSWORD>"}'

# 2. Rotate admin password
curl -s -b /tmp/ges.jar -X POST http://192.168.80.70:8090/auth/change-password \
  -H 'Content-Type: application/json' \
  -d '{"current_password":"<CURRENT_PASSWORD>","new_password":"<NEW_STRONG_PASSWORD>"}'

# 3. Rotate the default pb_tok_admin token (returns a new pb_tok_* token once)
curl -s -b /tmp/ges.jar -X POST http://192.168.80.70:8090/auth/accounts/admin/rotate-token

# 4. Clean up temporary cookie jar
rm -f /tmp/ges.jar
```

Export the newly rotated token in your operator shell (do not save in shell history):

```bash
read -r -s -p "Admin token: " ADMIN_TOKEN && echo
H="Authorization: Bearer $ADMIN_TOKEN"
```

---

## 6. Smoke Tests / Kiểm thử nhanh sau triển khai

Record all status codes in `docs/reports/ges-odc-deploy-smoke.md`:

```bash
BASE="http://192.168.80.70:8090"

# 1. Health & Air-Gap Auth Locks
curl -s "$BASE/health"                                           # 200
curl -s "$BASE/auth/config"                                      # "allow_registration": false
curl -s -o /dev/null -w '%{http_code}\n' -X POST "$BASE/auth/register" \
  -H 'Content-Type: application/json' \
  -d '{"username":"x1","password":"<CHANGE_ME_PASSWORD>","role":"admin"}'   # 403

# 2. Register, test, and sync Mac Mini LM Studio upstream + create public alias
curl -s -X POST "$BASE/admin/gateway/upstreams" -H "$H" -H 'Content-Type: application/json' \
  -d '{"upstream_id":"macmini-m5","display_name":"Mac Mini M5 Pro LM Studio","base_url":"http://<MAC_MINI_LAN_IP>:1234/v1","max_concurrent_requests":2,"max_queue_size":20}'
curl -s -X POST "$BASE/admin/gateway/upstreams/macmini-m5/test" -H "$H"
curl -s -X POST "$BASE/admin/gateway/upstreams/macmini-m5/sync-models" -H "$H"
curl -s -X POST "$BASE/admin/gateway/models" -H "$H" -H 'Content-Type: application/json' \
  -d '{"alias_id":"ges-coder-fast","display_name":"GES Coder Fast","upstream_id":"macmini-m5","upstream_model_name":"<RAW_MODEL_ID>"}'

# 3. Verify Air-Gap blocks public upstreams & external connectors
curl -s -o /dev/null -w '%{http_code}\n' -X POST "$BASE/admin/gateway/upstreams" -H "$H" \
  -H 'Content-Type: application/json' \
  -d '{"upstream_id":"bad","display_name":"blocked","base_url":"https://api.openai.com/v1"}'   # 400
curl -s -o /dev/null -w '%{http_code}\n' -X POST "$BASE/sources/google_drive/ingest" -H "$H"   # 403

# 4. Configure project policy ceiling & issue a scoped developer key
curl -s -X PUT "$BASE/admin/gateway/project-policies/ges-alpha" -H "$H" \
  -H 'Content-Type: application/json' \
  -d '{"allowed_models":["ges-coder-fast"],"max_rpm_limit":30,"max_tpm_limit":100000,"max_daily_token_limit":1000000,"max_key_ttl_days":30}'
curl -s -X POST "$BASE/pm/team/users/dev_01/keys" -H "$H" \
  -H 'Content-Type: application/json' \
  -d '{"key_type":"pat","project_id":"ges-alpha","ttl_days":30}'

# 5. Gateway inference & query-token rejection
read -r -s -p "Developer token: " DEV_TOKEN && echo
curl -s "$BASE/v1/models" -H "Authorization: Bearer $DEV_TOKEN"   # lists ges-coder-fast only
curl -s -N "$BASE/v1/chat/completions" -H "Authorization: Bearer $DEV_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"model":"ges-coder-fast","stream":true,"messages":[{"role":"user","content":"Say hello."}]}'
curl -s -o /dev/null -w '%{http_code}\n' "$BASE/v1/models?token=$DEV_TOKEN"   # 401

# 6. CodeVista RFC 8628 Device Flow from a developer workstation
codevista login --device --gateway-url "$BASE"
codevista whoami && codevista auth status --verify
```

---

## 7. Rollback / Hoàn tác an toàn

Stopping or rolling back Option A has **zero impact** on the existing `:8080` service, `projectbrain` Master DB, or `pb_proj_*` tenant DBs:
Dừng hoặc hoàn tác bản triển khai `:8090` **không ảnh hưởng** tới instance `:8080` và dữ liệu cũ:

```bash
# System service:
sudo systemctl stop projectbrain-ges
sudo systemctl disable projectbrain-ges

# User service (if used instead):
# systemctl --user stop projectbrain-ges && systemctl --user disable projectbrain-ges

# Optional: remove Nginx site config and reload
# sudo rm -f /etc/nginx/conf.d/projectbrain-ges.conf && sudo nginx -t && sudo systemctl reload nginx

# Optional: remove Mac Mini pf anchor if decommissioning LM Studio access
# Remove the two anchor lines from /etc/pf.conf, delete /etc/pf.anchors/com.ges.lmstudio, then:
# sudo pfctl -f /etc/pf.conf
```

The `projectbrain_ges` schema additions (migration `016` + 6 additive columns on `mcp_accounts`) are ignored by older revisions; keep `projectbrain_ges` intact for forensic audit or drop it **only** if explicitly approved by the database owner.
