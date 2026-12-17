# Hướng dẫn Triển khai Project-Brain v3.1.0 qua SSH (AI Operator), Cài đặt Client MCP Kit & Pilot Local LLM trên CPU 32GB RAM

Tài liệu kỹ thuật chuẩn hóa toàn bộ quy trình để **AI Agent trên Máy A** (hoặc kỹ sư DevOps) tự động **SSH sang Server B** triển khai **Project-Brain v3.1.0 + Local LLM (Ollama)** trên hạ tầng **CPU-only + 32GB RAM**, sau đó cài đặt/cài lại **Client MCP Kit** cho các máy Dev (Antigravity, Cursor, Claude Code, Codex, VS Code) và đo đạc **KPI Pilot** làm căn cứ xin đầu tư GPU.

> Mọi câu lệnh CLI, biến môi trường, đường dẫn file và REST/MCP endpoint trong tài liệu này đã được đối chiếu trực tiếp với mã nguồn Project-Brain (`pyproject.toml`, `src/projectbrain/main.py`, `src/projectbrain/core/config.py`, `src/projectbrain/server/api.py`, `src/projectbrain/server/routes/client_kit.py`, `src/projectbrain/server/routes/auth.py`, `src/projectbrain/server/routes/pm.py`, `scripts/install_client.sh`).

---

## Mục lục

1. [Tổng quan Mô hình Triển khai (Máy A có AI Agent → SSH → Server B + Máy Dev cài Client MCP Kit)](#1-tổng-quan-mô-hình-triển-khai)
2. [Master Prompt mẫu dành cho AI trên Máy A (SSH Autonomous Operator Prompt)](#2-master-prompt-mẫu-dành-cho-ai-trên-máy-a-ssh-autonomous-operator-prompt)
3. [Runbook Chi tiết Cài đặt Server B qua SSH (Từng bước cho AI & DevOps)](#3-runbook-chi-tiết-cài-đặt-server-b-qua-ssh)
4. [Hướng dẫn Cài đặt & Cài lại Cụm Client MCP trên Máy Dev / Tool AI](#4-hướng-dẫn-cài-đặt--cài-lại-cụm-client-mcp-trên-máy-dev--tool-ai)
5. [Đề xuất Model LLM Local chạy trên CPU + 32GB RAM cho Pilot Demo & Bộ KPI xin tài nguyên GPU](#5-đề-xuất-model-llm-local-chạy-trên-cpu--32gb-ram-cho-pilot-demo--bộ-kpi-xin-tài-nguyên-gpu)

---

## 1. Tổng quan Mô hình Triển khai

### 1.1 Kiến trúc Triển khai End-to-End

```mermaid
flowchart LR
    subgraph MachineA["Máy A (AI Operator / Laptop DevOps)"]
        AIAgent["AI Agent (Antigravity / Claude Code / Codex)"]
        SSHClient["SSH Client (Key Auth)"]
        AIAgent --> SSHClient
    end

    subgraph ServerB["Server B (Linux CPU-only + 32GB RAM)"]
        Nginx["Nginx Reverse Proxy (:80/:443)"]
        PBServer["Project-Brain v3.1.0 (FastAPI + Pure-ASGI MCP :8080)"]
        DB[("SQLite Multi-DB / PostgreSQL")]
        Blobs[("Raw Doc Blobs Dir")]
        Ollama["Ollama Local LLM + Embeddings (127.0.0.1:11434)"]

        Nginx --> PBServer
        PBServer --> DB
        PBServer --> Blobs
        PBServer --> Ollama
    end

    subgraph DevClients["Cụm Máy Dev & AI IDEs (Client MCP Kit)"]
        IDE1["Antigravity (.agents/skills + .mcp.json)"]
        IDE2["Cursor (.cursor/commands + .mcp.json)"]
        IDE3["Claude Code (.claude/commands + .mcp.json)"]
        IDE4["Codex & VS Code (AGENTS.md + mcp-proxy stdio)"]
    end

    SSHClient -- "SSH (Deploy, Hardening, Upgrade, Backup)" --> ServerB
    DevClients <-- "HTTP/SSE (/mcp/sse) & Streamable HTTP (/mcp-http) + /client-kit/*" --> Nginx
```

### 1.2 Bảng Biến môi trường chuẩn (100% khớp `config.py` & `server/`)

> Project-Brain đọc cấu hình theo thứ tự ưu tiên: **`projectbrain.toml` → biến môi trường tiền tố `PB_*` → biến kế thừa `OM_*` → giá trị mặc định** (xem `pb_getenv()` trong `src/projectbrain/core/config.py`). Khi triển khai production, nên đặt cấu hình phi-mật khẩu trong `projectbrain.toml` và thông tin nhạy cảm / đường dẫn môi trường trong `.env` (phân quyền `chmod 600 .env`).

| Biến môi trường | Khóa tương ứng trong `projectbrain.toml` | Mặc định | Ý nghĩa & Lưu ý Production |
|---|---|---|---|
| `PB_HOST` *(dùng cho `uvicorn` CLI)* | *(không có)* | `0.0.0.0` | `python -m projectbrain.main serve` bind cố định `0.0.0.0`. Nếu chạy sau Nginx và chỉ muốn lắng nghe nội bộ `127.0.0.1`, hãy khởi chạy qua `uvicorn projectbrain.server.api:create_app --factory --host "${PB_HOST:-127.0.0.1}" --port "${PB_PORT:-8080}"`. |
| `PB_PORT` *(hoặc `OM_PORT`)* | *(không có)* | `8080` | Cổng HTTP của Project-Brain REST API, Web Dashboard và MCP transports (`/mcp/sse`, `/mcp-http`). |
| `PB_DB_PATH` *(hoặc `OM_DB_PATH`)* | `[db].url = "sqlite:///..."` | `<cwd_project>.db` | Đường dẫn tuyệt đối file SQLite Master DB (ví dụ `/var/lib/projectbrain/db/master.sqlite`). |
| `PB_DB_URL` *(hoặc `OM_DB_URL`)* | `[db].url` | `""` | Connection string đầy đủ (`sqlite:////var/lib/projectbrain/db/master.sqlite` hoặc `postgresql://user:pass@127.0.0.1:5432/projectbrain`). Ưu tiên cao hơn `PB_DB_PATH`. |
| `PB_METADATA_BACKEND` *(hoặc `OM_METADATA_BACKEND`)* | `[db].backend` | `sqlite` | Chọn `sqlite` (Pilot 1–10 người) hoặc `postgres` (Production nhiều team đồng thời). Nếu dùng `postgres`, điền thêm `PB_PG_HOST`, `PB_PG_PORT`, `PB_PG_DB`, `PB_PG_USER`, `PB_PG_PASSWORD`. |
| `PB_MULTI_DB_ENABLED` *(hoặc `OM_MULTI_DB_ENABLED`)* | `[db].multi_db_enabled` | `true` | Bật kiến trúc cách ly 3 tầng Multi-DB/Multi-Schema cho từng dự án. Luôn giữ `true`. |
| `PB_DOC_BLOBS_DIR` *(lưu ý: tên thật trong mã nguồn là `PB_DOC_BLOBS_DIR`, không phải `PB_DOC_BLOB_ROOT`)* | *(không có)* | `<project_data>/doc_blobs` | Thư mục lưu file tài liệu gốc (DOCX/PDF/XLSX/PPTX) để tải về / so sánh phiên bản (`doc_versioning.py`). Kết hợp cùng `PB_STORE_RAW_DOC_BLOBS=true` và hạn mức `PB_MAX_PROJECT_BLOB_MB=2048`. |
| `PB_REQUIRE_REST_AUTH` | `[auth].require_rest_auth` | `false` | **BẮT BUỘC đặt `true` trên Server B** để yêu cầu xác thực Bearer Token / Session Cookie trên mọi route REST được bảo vệ (`/memory`, `/sources`, `/pm`, `/dms`, `/ba`, `/qa`, `/learning`, `/v3`, `/master`, ...). |
| `PB_ALLOW_REGISTRATION` | `[auth].allow_registration` | `true` | Đặt `false` nếu Admin muốn chủ động cấp tài khoản cho Pilot thay vì cho tự đăng ký. |
| `PB_CORS_ORIGINS` *(hoặc `PB_CORS_ALLOW_ORIGINS`)* | *(không có)* | `*` | Danh sách origin được phép gọi API (phân cách bằng dấu phẩy, ví dụ `https://pb.company.com,http://10.0.0.50:8080`). Khi không chứa `*`, server tự bật `allow_credentials=true` cho phiên đăng nhập Web UI. |
| `OLLAMA_URL` | `[ai].ollama_url` | `http://localhost:11434` | Địa chỉ Ollama daemon trên Server B (nên dùng `http://127.0.0.1:11434`). |
| `OLLAMA_MODEL` *(hoặc `PB_OLLAMA_MODEL` / `OM_OLLAMA_MODEL`)* | `[ai].ollama_model` | `llama3.2` | Model chat/reasoning mặc định của Ollama (ví dụ `qwen3-30b-a3b-pb` hoặc `qwen2.5:14b-instruct-q4_K_M`). |
| `PB_OLLAMA_VISION_MODEL` *(hoặc `OLLAMA_VISION_MODEL`)* | `[ai].ollama_vision_model` | `qwen2.5vl:7b` | Model Vision local nếu cần phân tích ảnh/sơ đồ bằng Ollama. |
| `PB_OLLAMA_EMBEDDING_MODEL` *(hoặc `OM_OLLAMA_EMBEDDING_MODEL`)* | *(không có)* | *(tự chọn)* | Tên model embedding trong Ollama, khuyến nghị `bge-m3` hoặc `nomic-embed-text`. |
| `PB_LOCAL_AI_URL` | `[ai].local_ai_base_url` | `""` | Endpoint OpenAI-compatible cục bộ (dùng khi chạy `vLLM`, `llama.cpp server` hoặc `LM Studio`, ví dụ `http://127.0.0.1:8000/v1`). |
| `PB_LOCAL_AI_MODEL` | `[ai].local_ai_model` | `""` | Tên model phục vụ tại `PB_LOCAL_AI_URL` (kèm `PB_LOCAL_AI_API_KEY`, mặc định `local-no-key`). |
| `OM_EMBED_KIND` *(hoặc `PB_EMBED_KIND`)* | `[ai].embedding_provider` | `synthetic` | Provider tạo vector embedding: `ollama` (khuyên dùng cho Pilot local), `synthetic` (nhẹ nhất, không tốn RAM), `sentence_transformers`, `openai`, `gemini`, `vllm`, `llamacpp`. |
| `PB_OCR_ENGINE` *(hoặc `OCR_ENGINE`)* | `[ocr].engine` | `auto` | Engine OCR tài liệu scan/ảnh: `auto`, `paddle`, `rapidocr`, `vision`, `off`. Trên server CPU-only nên đặt `PB_OCR_DEVICE=cpu`, `PB_OCR_ENABLE_MKLDNN=false`, `PB_OCR_PADDLE_LANG=vi` (hoặc `ch,vi` nếu có tài liệu Nhật/Trung). |
| `PB_CLIENT_KIT_ROOT` | *(không có)* | *(tự dò)* | Đường dẫn thư mục gốc chứa `.agents/skills` dùng để đóng gói `/client-kit/bundle.tar.gz` và `/client-kit/install.sh` (đặt `/opt/projectbrain/repo` khi chạy qua systemd). |

---

## 2. Master Prompt mẫu dành cho AI trên Máy A (SSH Autonomous Operator Prompt)

Sao chép prompt dưới đây, thay các placeholder trong dấu `<...>` rồi giao cho AI Agent trên **Máy A** (Antigravity, Claude Code, Codex, Cursor Agent).

```text
Bạn là AI DevOps & Deployment Operator đang chạy trên Máy A (local workstation).
Nhiệm vụ của bạn là triển khai (hoặc nâng cấp) máy chủ Project-Brain v3.1.0 + Ollama Local LLM lên Server B qua SSH, thực hiện hardening bảo mật bắt buộc, kiểm chứng toàn bộ endpoint, và sau đó cài đặt/cập nhật Client MCP Kit ngay trên Máy A + xuất lệnh cài 1 dòng cho đồng đội.

### THÔNG SỐ TRIỂN KHAI (Điền trước khi chạy)
- SSH Target          : <SSH_USER>@<SERVER_B_HOST> (port: <SSH_PORT_DEFAULT_22>)
- Thư mục cài đặt     : <INSTALL_DIR> (ví dụ: /opt/projectbrain)
- Git Repo URL/Branch : <GIT_REPO_URL> (branch: <GIT_BRANCH_DEFAULT_main>)
- Public Domain / IP  : <DOMAIN_OR_IP> (ví dụ: http://10.10.20.30:8080 hoặc https://pb.company.local)
- Project ID Pilot    : <PROJECT_ID> (ví dụ: erp-pilot)
- Source ID (tùy chọn): <SOURCE_ID> (ví dụ: backend-api; bỏ trống nếu chưa cần)
- Model LLM Pilot     : <OLLAMA_MODEL_DEFAULT_qwen3:30b-a3b>
- Embedding Model     : <OLLAMA_EMBED_DEFAULT_bge-m3>
- Workspace Máy A     : <LOCAL_WORKSPACE_DIR> (ví dụ: .)

### QUY TẮC AN TOÀN BẮT BUỘC (SAFETY GUARDRAILS — TUYỆT ĐỐI KHÔNG VI PHẠM)
1. KHÔNG BAO GIỜ in (echo/print/cat) mật khẩu admin, PAT token, API key, hay nội dung `.env` ra stdout, log hoặc báo cáo cuối cùng. Chỉ hiển thị 4 ký tự đầu + `***` nếu cần xác nhận. Khi tạo token/password mới, lưu vào file tạm quyền `chmod 600` trên Máy A hoặc chỉ báo vị trí file an toàn.
2. KHÔNG BAO GIỜ ghi đè, xóa hoặc chạy migration phá hủy trên SQLite/PostgreSQL production hiện có nếu chưa tạo bản backup có timestamp (`*.bak_YYYYMMDD_HHMMSS`) và kiểm tra dung lượng bản backup > 0.
3. KHÔNG khởi động lại (`systemctl restart`) dịch vụ đang chạy trước khi kiểm tra cấu hình hợp lệ (`python -c "import projectbrain"`, `nginx -t`, `systemd-analyze verify`).
4. DỪNG NGAY VÀ BÁO CÁO nếu Pre-flight Audit phát hiện bất kỳ điều kiện chặn nào:
   - RAM khả dụng < 24 GB (khi cài model 30B-A3B) hoặc tổng RAM < 16 GB;
   - Dung lượng đĩa trống tại `<INSTALL_DIR>` hoặc `/var/lib/projectbrain` hoặc `/usr/share/ollama` < 35 GB;
   - Cổng 8080 hoặc 11434 đang bị tiến trình lạ (không phải projectbrain/ollama) chiếm dụng;
   - Không có quyền `sudo` khi cần cấu hình `systemd`/Nginx.
5. Mọi thao tác cài đặt trên Server B phải chạy trong virtualenv riêng (`<INSTALL_DIR>/.venv`), tuyệt đối không dùng `pip install --break-system-packages` vào Python hệ thống, và KHÔNG cài `paddlepaddle-gpu` trên máy không có GPU NVIDIA.

### KẾ HOẠCH THỰC THI TỪNG BƯỚC
1. **Bước 0 — Pre-flight Audit trên Server B**:
   - SSH kiểm tra `lscpu` (số core, cờ AVX2/AVX-512), `free -h`, `df -h`, `python3 --version` (yêu cầu 3.11–3.14), `ss -tulpn | grep -E '8080|11434'`, `nvidia-smi` (xác nhận CPU-only).
   - Nếu không đạt ngưỡng an toàn -> dừng và báo cáo ngay.
2. **Bước 1 — Cài đặt / Nâng cấp Project-Brain Server**:
   - Nếu đã tồn tại DB production -> tạo backup timestamp trước khi pull code.
   - Clone hoặc `git pull --ff-only` repo vào `<INSTALL_DIR>/repo`.
   - Tạo `<INSTALL_DIR>/.venv`, nâng cấp `pip`, chạy `pip install -e .` (và `pip install -e ".[ocr-onnx]"` nếu cần OCR nhẹ CPU-only).
   - Xác minh import `defusedxml`, `openpyxl`, `docx`, `uvicorn`, `projectbrain.server.api`.
3. **Bước 2 — Cấu hình Production & Hardening**:
   - Ghi `<INSTALL_DIR>/repo/projectbrain.toml` và `<INSTALL_DIR>/.env` (`chmod 600`) với `PB_REQUIRE_REST_AUTH=true`, `PB_MULTI_DB_ENABLED=true`, `PB_DB_URL`, `PB_DOC_BLOBS_DIR`, `PB_CORS_ORIGINS`, `PB_CLIENT_KIT_ROOT=<INSTALL_DIR>/repo`, `OLLAMA_URL=http://127.0.0.1:11434`, `OM_EMBED_KIND=ollama`, `PB_OLLAMA_EMBEDDING_MODEL=<OLLAMA_EMBED_DEFAULT_bge-m3>`.
   - Cài đặt và kích hoạt systemd service `/etc/systemd/system/projectbrain.service` (chạy bằng user `projectbrain`, `Restart=always`, `MemoryMax=6G`).
   - Nếu có domain/Nginx: cấu hình reverse proxy với `proxy_buffering off; proxy_read_timeout 3600s;` cho `/mcp` và `/mcp-http`, kiểm tra `nginx -t` trước khi reload.
   - **Xoay bảo mật bắt buộc**:
     a) Dùng seed token tạm `pb_tok_admin` (chỉ nếu server mới cài lần đầu) gọi `POST /auth/change-password` để đặt mật khẩu Admin mạnh (>= 16 ký tự).
     b) Gọi `POST /auth/accounts/admin/rotate-token` để vô hiệu hóa vĩnh viễn `pb_tok_admin`.
     c) Gọi `POST /auth/api-keys` để tạo PAT riêng cho MCP Client (`role_scope=collaborator`, giới hạn `allowed_projects` nếu cần, `expires_in_days=90`).
     d) Kiểm chứng `pb_tok_admin` cũ trả về HTTP 401.
4. **Bước 3 — Cài đặt & Tối ưu Ollama trên CPU + 32GB RAM**:
   - Cài Ollama (nếu chưa có), cấu hình systemd override (`OLLAMA_HOST=127.0.0.1:11434`, `OLLAMA_NUM_PARALLEL=2`, `OLLAMA_MAX_LOADED_MODELS=2`, `OLLAMA_KEEP_ALIVE=15m`, `OLLAMA_FLASH_ATTENTION=1`).
   - Pull `<OLLAMA_MODEL_DEFAULT_qwen3:30b-a3b>` và `<OLLAMA_EMBED_DEFAULT_bge-m3>`, tạo Modelfile tối ưu `num_ctx 8192` để tránh tràn RAM/swap.
   - Gọi `PUT /pm/ai-settings` (bằng token admin đã xoay) để kết nối Project-Brain với Ollama, sau đó gọi `POST /pm/ai-settings/test` để xác nhận LLM trả lời thành công.
5. **Bước 4 — Verify toàn diện trên Server B**:
   - Kiểm tra `GET /health`, `GET /auth/verify`, `GET /sources/documents?project_id=<PROJECT_ID>`, `POST /pm/search`, `GET /client-kit/manifest`, và `python3 -m projectbrain.main hardware-status`.
6. **Bước 5 — Cài Client MCP Kit trên Máy A & Xuất lệnh cho đồng đội**:
   - Trên Máy A, chạy `curl -fsSL <DOMAIN_OR_IP>/client-kit/install.sh | bash -s -- --target-dir <LOCAL_WORKSPACE_DIR> --server-url <DOMAIN_OR_IP> --token <PAT_MOI_TAO> --project-id <PROJECT_ID> --ide all --non-interactive`.
   - Kiểm chứng kết nối MCP thực tế từ Máy A:
     `python3 -m projectbrain.main mcp-proxy --url <DOMAIN_OR_IP> --token <PAT_MOI_TAO> --transport auto --project-id <PROJECT_ID> --check`
   - Trả về báo cáo tóm tắt (KHÔNG kèm secret rõ ràng), trạng thái từng kiểm chứng, và mẫu lệnh 1 dòng (để placeholder `<YOUR_PAT_TOKEN>`) để gửi cho các lập trình viên khác trong team.
```

---

## 3. Runbook Chi tiết Cài đặt Server B qua SSH

Phần này vừa là tài liệu tham chiếu từng bước cho kỹ sư DevOps, vừa là chuẩn lệnh để AI Agent trên Máy A thực thi qua SSH.

### Bước 0 — Pre-flight Audit trên Server B

Chạy một lệnh SSH tổng hợp kiểm tra phần cứng, Python, đĩa cứng và cổng mạng trước khi cài:

```bash
ssh <SSH_USER>@<SERVER_B_HOST> 'bash -s' <<'EOF'
set -euo pipefail
echo "=== 1. OS & Kernel ==="
uname -a
cat /etc/os-release | grep -E '^(NAME|VERSION)=' || true

echo "=== 2. CPU Cores & AVX Flags ==="
lscpu | grep -E 'Model name|CPU\(s\):|Thread|Core|Socket|Flags' | head -n 10
grep -oE 'avx512f|avx2|avx' /proc/cpuinfo | sort -u || echo "WARNING: No AVX detected (LLM CPU inference will be slow)"

echo "=== 3. RAM & Swap ==="
free -h

echo "=== 4. Disk Space ==="
df -h / /opt /var /tmp

echo "=== 5. Python Version (Recommend 3.11 - 3.14) ==="
python3 --version
python3 -m venv --help >/dev/null 2>&1 && echo "python3-venv: OK" || echo "MISSING: install python3-venv"

echo "=== 6. Port Availability (8080, 11434) ==="
ss -tulpn 2>/dev/null | grep -E ':(8080|11434)\b' || echo "Ports 8080 & 11434 are FREE"

echo "=== 7. GPU Check ==="
command -v nvidia-smi >/dev/null 2>&1 && nvidia-smi --query-gpu=name,memory.total --format=csv,noheader || echo "CPU-Only Server confirmed"
EOF
```

**Tiêu chí đạt Pre-flight cho Pilot 32GB CPU-only:**
- CPU có cờ `avx2` (hoặc `avx512f`), khuyến nghị từ **8 vCPU trở lên**.
- RAM vật lý **32 GB** (trống khả dụng ≥ 24 GB nếu dùng model 30B-A3B, hoặc ≥ 14 GB nếu dùng model 14B).
- Đĩa trống tối thiểu **40–60 GB** (model Ollama 30B-A3B tốn ~19 GB, `bge-m3` ~1.2 GB, venv + DB + raw blobs ~10–20 GB).
- Python **3.11 – 3.14** kèm `python3-venv`, `git`, `curl`, `sqlite3`, `build-essential`.

---

### Bước 1 — Cài đặt Project-Brain Server

```bash
# 1. Cài gói hệ thống (Ubuntu / Debian)
sudo apt-get update
sudo apt-get install -y git curl jq sqlite3 python3-venv python3-dev build-essential nginx

# 2. Tạo user hệ thống chạy dịch vụ (không chạy bằng root)
sudo id -u projectbrain >/dev/null 2>&1 || sudo useradd -r -m -d /var/lib/projectbrain -s /bin/bash projectbrain
sudo mkdir -p /opt/projectbrain /var/lib/projectbrain/db /var/lib/projectbrain/doc_blobs /var/log/projectbrain
sudo chown -R projectbrain:projectbrain /opt/projectbrain /var/lib/projectbrain /var/log/projectbrain

# 3. Clone mã nguồn Project-Brain
sudo -u projectbrain git clone <GIT_REPO_URL> /opt/projectbrain/repo
# (Nếu đã clone trước đó: sudo -u projectbrain git -C /opt/projectbrain/repo pull --ff-only)

# 4. Tạo Python virtualenv riêng & cài đặt
sudo -u projectbrain python3 -m venv /opt/projectbrain/.venv
sudo -u projectbrain /opt/projectbrain/.venv/bin/pip install --upgrade pip wheel setuptools
sudo -u projectbrain /opt/projectbrain/.venv/bin/pip install -e /opt/projectbrain/repo
```

> [!IMPORTANT]
> **Lưu ý tránh lỗi `paddlepaddle-gpu` trên Server CPU-only:**
> - Lệnh `pip install -e /opt/projectbrain/repo` mặc định cài đầy đủ core dependencies (`fastapi`, `uvicorn`, `mcp`, `defusedxml`, `openpyxl`, `python-docx`, `pdfplumber`, `python-pptx`, `psycopg2-binary`, `graphifyy`) và **không kéo theo thư viện GPU**.
> - Nếu cần bật OCR local cho PDF scan / ảnh trên CPU: dùng extra **`ocr-onnx`** (nhẹ nhất, khuyến nghị cho server 32GB CPU-only) hoặc **`ocr-cpu`**:
>   ```bash
>   # Khuyến nghị nhẹ cho CPU-only:
>   sudo -u projectbrain /opt/projectbrain/.venv/bin/pip install -e "/opt/projectbrain/repo[ocr-onnx]"
>   # Hoặc PaddleOCR bản CPU:
>   # sudo -u projectbrain /opt/projectbrain/.venv/bin/pip install -e "/opt/projectbrain/repo[ocr-cpu]"
>   ```
> - **TUYỆT ĐỐI KHÔNG** chạy `pip install -e ".[ocr-gpu]"` hay `pip install -e ".[graphify-cuda]"` trên Server B không có GPU vì sẽ gây lỗi thiếu CUDA runtime (`libcudart.so`).

**Kiểm chứng các gói cốt lõi sau cài đặt:**

```bash
sudo -u projectbrain /opt/projectbrain/.venv/bin/python -c \
  "import uvicorn, defusedxml, openpyxl, docx, mcp, projectbrain.server.api; print('ALL_CORE_IMPORTS_OK')"

sudo -u projectbrain /opt/projectbrain/.venv/bin/python -m projectbrain.main hardware-status
```

---

### Bước 2 — Cấu hình Production (`projectbrain.toml` + `.env`) & Bảo mật bắt buộc

#### 2.1 Tạo `projectbrain.toml` và `.env`

Tạo `/opt/projectbrain/repo/projectbrain.toml`:

```toml
[db]
backend = "sqlite"
url = "sqlite:////var/lib/projectbrain/db/master.sqlite"
multi_db_enabled = true

[auth]
require_rest_auth = true
allow_registration = false
default_signup_role = "collaborator"
session_ttl_hours = 24
lockout_max_attempts = 5
lockout_seconds = 300

[ai]
ollama_url = "http://127.0.0.1:11434"
ollama_model = "qwen3-30b-a3b-pb"
embedding_provider = "ollama"
embed_device = "cpu"

[graphify]
device = "cpu"
workers = 4
semantic_engine = "ollama"
fallback_to_cpu = true

[ocr]
engine = "auto"
device = "cpu"
cpu_threads = 4
enable_mkldnn = false
fallback_to_cpu = true
paddle_lang = "vi"
```

> Nếu nâng cấp sang PostgreSQL cho nhiều team dùng đồng thời, đổi `[db]` thành `backend = "postgres"` và đặt `PB_DB_URL=postgresql://pb_user:<STRONG_PASS>@127.0.0.1:5432/projectbrain` trong `.env`.

Tạo `/opt/projectbrain/.env` (quyền `600`, chỉ user `projectbrain` đọc được):

```bash
sudo -u projectbrain tee /opt/projectbrain/.env >/dev/null <<'EOF'
# Network & Runtime
PB_HOST=127.0.0.1
PB_PORT=8080
PB_CLIENT_KIT_ROOT=/opt/projectbrain/repo

# Database & Raw Document Blobs
PB_DB_URL=sqlite:////var/lib/projectbrain/db/master.sqlite
PB_MULTI_DB_ENABLED=true
PB_DOC_BLOBS_DIR=/var/lib/projectbrain/doc_blobs
PB_STORE_RAW_DOC_BLOBS=true
PB_MAX_PROJECT_BLOB_MB=4096

# Security & CORS (thay bằng Domain/IP thực tế của Server B)
PB_REQUIRE_REST_AUTH=true
PB_ALLOW_REGISTRATION=false
PB_CORS_ORIGINS=https://pb.company.local,http://<SERVER_B_HOST>:8080

# Local LLM & Embeddings (Ollama CPU-only)
OLLAMA_URL=http://127.0.0.1:11434
OLLAMA_MODEL=qwen3-30b-a3b-pb
OM_EMBED_KIND=ollama
PB_OLLAMA_EMBEDDING_MODEL=bge-m3

# Optional OpenAI-compatible Local AI (để trống nếu dùng trực tiếp Ollama)
PB_LOCAL_AI_URL=
PB_LOCAL_AI_MODEL=

# OCR CPU-only
PB_OCR_ENGINE=auto
PB_OCR_DEVICE=cpu
PB_OCR_ENABLE_MKLDNN=false
PB_OCR_PADDLE_LANG=vi
EOF
sudo chmod 600 /opt/projectbrain/.env
sudo chown projectbrain:projectbrain /opt/projectbrain/.env
```

#### 2.2 Tạo `systemd` Service (`/etc/systemd/system/projectbrain.service`)

```ini
[Unit]
Description=Project-Brain v3.1.0 Server (REST API, Web UI & MCP Transports)
After=network-online.target ollama.service
Wants=network-online.target

[Service]
Type=simple
User=projectbrain
Group=projectbrain
WorkingDirectory=/opt/projectbrain/repo
EnvironmentFile=/opt/projectbrain/.env
ExecStart=/opt/projectbrain/.venv/bin/uvicorn projectbrain.server.api:create_app \
    --factory \
    --host ${PB_HOST} \
    --port ${PB_PORT} \
    --proxy-headers \
    --forwarded-allow-ips=127.0.0.1
Restart=always
RestartSec=5
TimeoutStopSec=30

# Giới hạn tài nguyên an toàn để không tranh RAM với Ollama trên server 32GB
MemoryHigh=4G
MemoryMax=6G
LimitNOFILE=65535

# Hardening cơ bản cho systemd
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ReadWritePaths=/var/lib/projectbrain /var/log/projectbrain /opt/projectbrain/repo

StandardOutput=journal
StandardError=journal
SyslogIdentifier=projectbrain

[Install]
WantedBy=multi-user.target
```

> [!NOTE]
> Nếu không dùng Nginx và muốn mở thẳng cổng `8080` ra LAN nội bộ, chỉ cần đổi `PB_HOST=0.0.0.0` trong `/opt/projectbrain/.env` (hoặc chạy `ExecStart=/opt/projectbrain/.venv/bin/python -m projectbrain.main serve`).

Kích hoạt và khởi chạy service:

```bash
sudo systemctl daemon-reload
sudo systemd-analyze verify /etc/systemd/system/projectbrain.service
sudo systemctl enable --now projectbrain.service
sudo systemctl status projectbrain.service --no-pager
```

#### 2.3 Cấu hình Nginx Reverse Proxy (Web UI + MCP SSE `/mcp` & Streamable HTTP `/mcp-http`)

Tạo `/etc/nginx/sites-available/projectbrain`:

```nginx
upstream projectbrain_upstream {
    server 127.0.0.1:8080;
    keepalive 32;
}

server {
    listen 80;
    server_name pb.company.local <SERVER_B_HOST>;

    # Tăng giới hạn upload cho tài liệu DOCX/PDF/XLSX/PPTX lớn
    client_max_body_size 100M;

    # 1. MCP SSE transport (/mcp/sse & /mcp/messages/) — BẮT BUỘC tắt buffering & tăng timeout
    location /mcp {
        proxy_pass http://projectbrain_upstream;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header Connection "";

        proxy_buffering off;
        proxy_cache off;
        chunked_transfer_encoding on;
        proxy_read_timeout 3600s;
        proxy_send_timeout 3600s;
        add_header X-Accel-Buffering no;
    }

    # 2. MCP Streamable HTTP transport (/mcp-http) — giữ header Mcp-Session-Id & tắt buffering
    location /mcp-http {
        proxy_pass http://projectbrain_upstream;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header Connection "";

        proxy_buffering off;
        proxy_cache off;
        proxy_read_timeout 3600s;
        proxy_send_timeout 3600s;
        add_header X-Accel-Buffering no;
    }

    # 3. REST API, Client Kit & Web Dashboard (bao gồm LLM generation mất thời gian trên CPU)
    location / {
        proxy_pass http://projectbrain_upstream;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";

        proxy_read_timeout 600s;
        proxy_send_timeout 600s;
    }
}
```

Kiểm tra cấu hình và reload Nginx:

```bash
sudo ln -sf /etc/nginx/sites-available/projectbrain /etc/nginx/sites-enabled/projectbrain
sudo rm -f /etc/nginx/sites-enabled/default
sudo nginx -t && sudo systemctl reload nginx
```

#### 2.4 Bảo mật bắt buộc sau khi khởi chạy lần đầu (Đặt mật khẩu Admin, Xoay `pb_tok_admin`, Tạo PAT)

Khi DB khởi tạo lần đầu, Project-Brain tạo tài khoản `admin` với seed token mặc định `pb_tok_admin`. **Phải thay thế ngay lập tức** trước khi mở cho team:

```bash
# Chạy ngay trên Server B (qua localhost để không lộ seed token ra mạng)
PB_LOCAL="http://127.0.0.1:8080"
SEED_TOK="pb_tok_admin"

# 1. Đặt mật khẩu mạnh cho tài khoản admin (tối thiểu 8 ký tự, khuyến nghị >= 16 ký tự)
ADMIN_PASS="$(python3 -c 'import secrets; print(secrets.token_urlsafe(18))')"
curl -fsS -X POST "${PB_LOCAL}/auth/change-password" \
  -H "Authorization: Bearer ${SEED_TOK}" \
  -H "Content-Type: application/json" \
  -d "{\"current_password\": null, \"new_password\": \"${ADMIN_PASS}\", \"revoke_other_sessions\": true}" | jq .

# 2. Xoay (vô hiệu hóa vĩnh viễn) default seed token 'pb_tok_admin'
ADMIN_NEW_TOK="$(curl -fsS -X POST "${PB_LOCAL}/auth/accounts/admin/rotate-token" \
  -H "Authorization: Bearer ${SEED_TOK}" | jq -r '.token')"

# 3. Kiểm chứng seed token cũ đã bị từ chối (kỳ vọng HTTP 401)
HTTP_CODE="$(curl -s -o /dev/null -w '%{http_code}' -H "Authorization: Bearer pb_tok_admin" "${PB_LOCAL}/auth/verify")"
echo "Old seed token HTTP status (must be 401): ${HTTP_CODE}"

# 4. Tạo Personal Access Token (PAT) riêng cho cụm MCP Client (hạn 90 ngày, quyền collaborator)
MCP_PAT="$(curl -fsS -X POST "${PB_LOCAL}/auth/api-keys" \
  -H "Authorization: Bearer ${ADMIN_NEW_TOK}" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "pilot-dev-mcp-client",
    "role_scope": "collaborator",
    "allowed_tools": "*",
    "allowed_projects": "*",
    "expires_in_days": 90
  }' | jq -r '.api_key // .token')"

# 5. Lưu credentials vào file chỉ root/admin đọc được (KHÔNG echo ra terminal công khai)
umask 077
cat > /root/projectbrain-initial-secrets.txt <<EOF
ADMIN_USERNAME=admin
ADMIN_PASSWORD=${ADMIN_PASS}
ADMIN_ROTATED_TOKEN=${ADMIN_NEW_TOK}
PILOT_MCP_PAT=${MCP_PAT}
EOF
echo "Saved secrets securely to /root/projectbrain-initial-secrets.txt (chmod 600)."
```

---

### Bước 3 — Cài đặt & Cấu hình Local LLM (Ollama) cho CPU + 32GB RAM

#### 3.1 Cài Ollama và tinh chỉnh `systemd` override cho 32GB RAM

```bash
# 1. Cài đặt Ollama trên Linux
curl -fsSL https://ollama.com/install.sh | sh

# 2. Cấu hình systemd override tối ưu cho CPU-only + 32GB RAM
sudo mkdir -p /etc/systemd/system/ollama.service.d
sudo tee /etc/systemd/system/ollama.service.d/override.conf >/dev/null <<'EOF'
[Service]
# Chỉ lắng nghe nội bộ để tránh lộ cổng Ollama ra ngoài mạng
Environment="OLLAMA_HOST=127.0.0.1:11434"
# Phục vụ tối đa 2 request song song để không phình KV cache làm tràn 32GB RAM
Environment="OLLAMA_NUM_PARALLEL=2"
# Giữ tối đa 2 model trong RAM cùng lúc (1 LLM chính + 1 Embedding model)
Environment="OLLAMA_MAX_LOADED_MODELS=2"
# Giải phóng RAM sau 15 phút không có truy vấn
Environment="OLLAMA_KEEP_ALIVE=15m"
# Bật Flash Attention giúp giảm tiêu thụ RAM cho KV Cache
Environment="OLLAMA_FLASH_ATTENTION=1"
EOF

sudo systemctl daemon-reload
sudo systemctl enable --now ollama
sudo systemctl status ollama --no-pager
```

#### 3.2 Tải Model khuyến nghị & Kiểm tra Ollama

(Xem phân tích chọn Tier 1 / Tier 2 / Tier 3 chi tiết tại [Mục 5](#5-đề-xuất-model-llm-local-chạy-trên-cpu--32gb-ram-cho-pilot-demo--bộ-kpi-xin-tài-nguyên-gpu).)

```bash
# Pull Embedding model đa ngôn ngữ (VI/EN/JA, ~1.2 GB RAM)
ollama pull bge-m3

# Pull Model LLM chính Tier 1 cho CPU 32GB (MoE 30B tổng / 3B active, ~18.5 GB RAM)
ollama pull qwen3:30b-a3b
# (Hoặc Tier 2 siêu an toàn RAM ~9 GB: ollama pull qwen2.5:14b-instruct-q4_K_M)

# Tạo alias Modelfile giới hạn num_ctx=8192 để đảm bảo không chạm swap
cat > /tmp/Modelfile.qwen3-30b-a3b-pb <<'EOF'
FROM qwen3:30b-a3b
PARAMETER num_ctx 8192
PARAMETER temperature 0.2
EOF
ollama create qwen3-30b-a3b-pb -f /tmp/Modelfile.qwen3-30b-a3b-pb
rm -f /tmp/Modelfile.qwen3-30b-a3b-pb

# Kiểm tra danh sách model đã sẵn sàng
ollama list
```

#### 3.3 Kết nối Project-Brain với Ollama qua REST API (không cần restart server)

Project-Brain hỗ trợ cập nhật cấu hình AI runtime qua `PUT /pm/ai-settings` (lưu bền vững vào bảng `auth_settings` và đồng bộ live vào `env`):

```bash
PB_LOCAL="http://127.0.0.1:8080"
ADMIN_TOK="<ADMIN_ROTATED_TOKEN>"

# 1. Cấu hình Ollama làm LLM + Embedding provider chính
curl -fsS -X PUT "${PB_LOCAL}/pm/ai-settings?probe_ollama=true" \
  -H "Authorization: Bearer ${ADMIN_TOK}" \
  -H "Content-Type: application/json" \
  -d '{
    "provider": "ollama",
    "ollama_url": "http://127.0.0.1:11434",
    "ollama_model": "qwen3-30b-a3b-pb",
    "emb_kind": "ollama",
    "fallback_to_local_rag": true
  }' | jq .

# 2. Kiểm thử kết nối trực tiếp từ Project-Brain -> Ollama
curl -fsS -X POST "${PB_LOCAL}/pm/ai-settings/test" \
  -H "Authorization: Bearer ${ADMIN_TOK}" \
  -H "Content-Type: application/json" \
  -d '{"provider": "ollama"}' | jq .
```

> Nếu sau này chuyển sang dùng `vLLM` hoặc `llama.cpp server` (OpenAI-compatible), chỉ cần đặt `"provider": "local_ai"`, `"local_ai_base_url": "http://127.0.0.1:8000/v1"`, `"local_ai_model": "<model_name>"`.

---

### Bước 4 — Checklist Verify sau cài đặt

Chạy script kiểm chứng nhanh toàn bộ 6 điểm cốt lõi:

```bash
PB_URL="http://<SERVER_B_HOST>:8080"   # hoặc https://pb.company.local
TOKEN="<PILOT_MCP_PAT>"
PROJECT_ID="<PROJECT_ID>"

echo "1. Health Check:"
curl -fsS "${PB_URL}/health" | jq .

echo "2. Auth Verify (PAT hợp lệ):"
curl -fsS -H "Authorization: Bearer ${TOKEN}" "${PB_URL}/auth/verify" | jq .

echo "3. Document Hub List:"
curl -fsS -H "Authorization: Bearer ${TOKEN}" \
  "${PB_URL}/sources/documents?project_id=${PROJECT_ID}&status=active" | jq '{status, total}'

echo "4. Unified Copilot / PM Search:"
curl -fsS -X POST "${PB_URL}/pm/search" \
  -H "Authorization: Bearer ${TOKEN}" \
  -H "Content-Type: application/json" \
  -d "{\"project_id\":\"${PROJECT_ID}\",\"query\":\"kiến trúc hệ thống\",\"branch\":\"main\",\"limit\":5}" | jq 'keys'

echo "5. Client Kit Manifest:"
curl -fsS "${PB_URL}/client-kit/manifest" | jq '{status, file_count, skills: (.skills | length), workflows: (.workflows | length)}'

echo "6. MCP Streamable HTTP & SSE Probe (từ máy có Python + mcp):"
/opt/projectbrain/.venv/bin/python -m projectbrain.main mcp-proxy \
  --url "${PB_URL}" --token "${TOKEN}" --transport auto --project-id "${PROJECT_ID}" --check | jq '{status, transport, tools_count}'
```

| Hạng mục kiểm chứng | Kết quả mong đợi |
|---|---|
| `GET /health` | `{"status": "ok", "service": "projectbrain-py"}` |
| `GET /auth/verify` (với `pb_tok_admin`) | **HTTP 401** (đã vô hiệu hóa seed token mặc định) |
| `GET /auth/verify` (với PAT mới) | **HTTP 200**, trả về `username`, `role`, `capabilities` |
| `POST /pm/ai-settings/test` | Kết nối Ollama thành công, không timeout |
| `GET /sources/documents` & `POST /pm/search` | HTTP 200, không báo lỗi quyền / DB |
| `mcp-proxy --check` | `"status": "ok"`, `"transport": "streamable-http"` (hoặc `"sse"`), `tools_count > 40` |

---

### Bước 5 — Quy trình Nâng cấp (Upgrade) & Backup/Rollback không mất dữ liệu

#### 5.1 Backup chuẩn trước mọi đợt nâng cấp (hoặc đặt cron hằng đêm)

```bash
TS="$(date +%Y%m%d_%H%M%S)"
BACKUP_DIR="/var/backups/projectbrain/${TS}"
sudo mkdir -p "${BACKUP_DIR}"

# 1. Backup nóng SQLite an toàn (dùng sqlite3 .backup tránh lỗi lock/WAL hỏng file)
for dbfile in /var/lib/projectbrain/db/*.sqlite /var/lib/projectbrain/db/*.db; do
  [ -f "${dbfile}" ] || continue
  base="$(basename "${dbfile}")"
  sudo sqlite3 "${dbfile}" ".backup '${BACKUP_DIR}/${base}'"
done

# (Nếu dùng PostgreSQL: sudo -u postgres pg_dump -Fc projectbrain > "${BACKUP_DIR}/projectbrain.pgdump")

# 2. Backup Raw Doc Blobs & Cấu hình
sudo tar -czf "${BACKUP_DIR}/doc_blobs.tar.gz" -C /var/lib/projectbrain doc_blobs
sudo cp /opt/projectbrain/.env /opt/projectbrain/repo/projectbrain.toml "${BACKUP_DIR}/"
sudo chmod -R 600 "${BACKUP_DIR}"
echo "Backup completed at ${BACKUP_DIR}"
ls -lh "${BACKUP_DIR}"
```

#### 5.2 Upgrade Zero-Data-Loss

```bash
# Ghi lại commit hiện tại để rollback nhanh nếu cần
PREV_COMMIT="$(sudo -u projectbrain git -C /opt/projectbrain/repo rev-parse HEAD)"
echo "Current commit: ${PREV_COMMIT}"

# Pull phiên bản mới & cập nhật dependency
sudo -u projectbrain git -C /opt/projectbrain/repo fetch origin
sudo -u projectbrain git -C /opt/projectbrain/repo pull --ff-only
sudo -u projectbrain /opt/projectbrain/.venv/bin/pip install -e /opt/projectbrain/repo

# Smoke test import trước khi restart
sudo -u projectbrain /opt/projectbrain/.venv/bin/python -c "import projectbrain.server.api; print('IMPORT_OK')"

# Restart & verify
sudo systemctl restart projectbrain.service
sleep 2
curl -fsS http://127.0.0.1:8080/health && echo ""
```

#### 5.3 Rollback khẩn cấp

```bash
sudo systemctl stop projectbrain.service
sudo -u projectbrain git -C /opt/projectbrain/repo checkout "${PREV_COMMIT}"
sudo -u projectbrain /opt/projectbrain/.venv/bin/pip install -e /opt/projectbrain/repo
# Nếu cần khôi phục DB từ bản backup trước nâng cấp:
# sudo cp "${BACKUP_DIR}/master.sqlite" /var/lib/projectbrain/db/master.sqlite
# sudo chown projectbrain:projectbrain /var/lib/projectbrain/db/master.sqlite
sudo systemctl start projectbrain.service
```

---

## 4. Hướng dẫn Cài đặt & Cài lại Cụm Client MCP trên Máy Dev / Tool AI

### 4.1 Client MCP Kit bao gồm những gì?

Khi chạy trình cài đặt từ Server B (hoặc từ local kit), các thành phần sau sẽ được cài an toàn vào thư mục dự án (`--target-dir`) của lập trình viên:

| Thành phần | Mục đích | Hành vi khi cài lại / nâng cấp |
|---|---|---|
| `.agents/skills/**` (`SKILL.md`, `references/`, `sub/README.md`) | Toàn bộ bộ skill chuẩn hóa của Project-Brain (Spec, Plan, Build, Test, Review, Security, Orchestrator...) | Cập nhật bản mới nhất từ server |
| `.agents/skills/*/sub/*.md` *(trừ `README.md`)* | Quy tắc tùy biến riêng cho từng repo (stack, convention, domain rules) | **BẢO TOÀN 100%** — `safe_install_kit_tree()` và `install_client.sh` **không bao giờ ghi đè hay xóa** các file trong `sub/` của dự án! |
| `.agents/workflows/*.md` | Bộ lệnh `/pb-bootstrap`, `/pb-orchestrate`, `/pb-spec`, `/pb-plan`, `/pb-build`, `/pb-test`, `/pb-review`, `/pb-security`, `/pb-sync` cho Antigravity | Cập nhật bản mới nhất |
| `.claude/commands/*.md` | Bộ slash command `/pb-*` cho Claude Code | Cài khi `--ide` chứa `all` hoặc `claude` |
| `.cursor/commands/*.md` | Bộ slash command `/pb-*` cho Cursor | Cài khi `--ide` chứa `all` hoặc `cursor` |
| `AGENTS.md` | Quy tắc điều phối chuẩn chung cho Codex / Cursor / Claude Code / Antigravity | Chỉ cài mới nếu dự án chưa có `AGENTS.md` |
| `.mcp.json` | Cấu hình kết nối 2 server MCP (`projectbrain` qua `/mcp/sse` và `projectbrain-http` qua `/mcp-http`) | **Merge an toàn** vào `mcpServers`, giữ nguyên các MCP server khác của Dev (tự backup `.mcp.json.bak` nếu JSON cũ bị lỗi cú pháp) |

---

### 4.2 Cách 1 — Cài 1 dòng từ Server B (Zero-clone — Khuyên dùng cho toàn team)

Lập trình viên **không cần clone repo Project-Brain**. Chạy trực tiếp ngay trong thư mục gốc repo dự án đang làm việc:

**macOS / Linux:**

```bash
curl -fsSL http://<SERVER_B_HOST>:8080/client-kit/install.sh | bash -s -- \
  --target-dir . \
  --server-url http://<SERVER_B_HOST>:8080 \
  --token <YOUR_PAT_TOKEN> \
  --project-id <PROJECT_ID> \
  --source-id <SOURCE_ID> \
  --ide all \
  --bootstrap \
  --non-interactive
```

*(Nếu dự án đơn lẻ chưa tách nhiều sub-source, bỏ dòng `--source-id <SOURCE_ID>`. Nếu chỉ muốn cài kit chưa chạy index ngay, bỏ `--bootstrap`.)*

**Windows (PowerShell):**

```powershell
iwr -useb http://<SERVER_B_HOST>:8080/client-kit/install.ps1 | iex
# Hoặc tải về rồi truyền tham số rõ ràng:
iwr -useb http://<SERVER_B_HOST>:8080/client-kit/install.ps1 -OutFile install_pb.ps1
.\install_pb.ps1 -TargetDir . -ServerUrl "http://<SERVER_B_HOST>:8080" -Token "<YOUR_PAT_TOKEN>" -ProjectId "<PROJECT_ID>" -Ide all -Bootstrap
Remove-Item install_pb.ps1
```

**Danh sách đầy đủ flags của `install.sh`:**
- `--target-dir <dir>`: Thư mục dự án đích (mặc định `.`).
- `--server-url <url>` *(hoặc `--url`)*: URL Server B (khi tải từ `/client-kit/install.sh`, server tự inject `PB_DEFAULT_SERVER_URL`).
- `--token <tok>`: PAT token cá nhân / nhóm (`pb_pat_...`).
- `--project-id <id>`: Mã dự án trên Project-Brain (mặc định lấy tên thư mục đích).
- `--source-id <id>`: Mã sub-source cho mô hình multi-source (`backend-api`, `frontend-web`, ...).
- `--ide <name>`: Chọn IDE đích: `all` (mặc định), `claude`, `cursor`, `antigravity`, `codex` (hỗ trợ ghép bằng dấu phẩy, ví dụ `--ide antigravity,cursor`).
- `--bootstrap`: Tự gọi `POST <SERVER_URL>/master/hub/bootstrap` ngay sau khi cài kit để đăng ký workspace và đồng bộ graph.
- `--non-interactive` *(hoặc `-y`)*: Chạy không hỏi tương tác (dùng cho CI/AI Agent).

---

### 4.3 Cách 2 — Cài / Cài lại bằng Python CLI (`client-install`)

Khi máy Dev đã cài gói Python `projectbrain` (hoặc có bản clone local):

```bash
# Chế độ Remote (tải bundle.tar.gz từ Server B & ghi .mcp.json):
python3 -m projectbrain.main client-install \
  --target-dir /path/to/your-project \
  --server-url http://<SERVER_B_HOST>:8080 \
  --token <YOUR_PAT_TOKEN> \
  --project-id <PROJECT_ID> \
  --source-id <SOURCE_ID> \
  --ide all \
  --bootstrap

# Chế độ Offline / Local Kit (cài từ bản clone Project-Brain có sẵn trên máy):
python3 -m projectbrain.main client-install \
  --target-dir /path/to/your-project \
  --local-kit /path/to/Project-Brain \
  --server-url http://<SERVER_B_HOST>:8080 \
  --token <YOUR_PAT_TOKEN> \
  --project-id <PROJECT_ID> \
  --ide all
```

---

### 4.4 Cài lại sạch (Clean Reinstall / Đổi Server URL / Đổi Token / Fix IDE không nhận Tool)

Khi cần **đổi IP/Domain Server B**, **xoay PAT token mới**, hoặc **sửa lỗi IDE không nạp được danh sách MCP tool**:

#### Bước A — Dọn sạch cấu hình cũ (vẫn giữ nguyên `.agents/skills/*/sub/*.md`)

```bash
cd /path/to/your-project

# 1. Sao lưu .mcp.json cũ nếu có nhiều MCP server khác
[ -f .mcp.json ] && cp .mcp.json .mcp.json.backup.$(date +%Y%m%d_%H%M%S)

# 2. Xóa các workflow/command cũ để đảm bảo không còn file rác từ bản cũ
rm -rf .agents/workflows .claude/commands .cursor/commands
# (KHÔNG xóa .agents/skills/*/sub/*.md — chỉ cài đè lại bằng install.sh / client-install)

# 3. Nếu muốn tạo .mcp.json mới hoàn toàn cho Project-Brain (chú ý: chỉ xóa nếu không có MCP server khác)
# rm -f .mcp.json
```

#### Bước B — Chạy cài lại theo từng IDE mục tiêu

- **Antigravity**:
  ```bash
  curl -fsSL http://<SERVER_B_HOST>:8080/client-kit/install.sh | bash -s -- \
    --target-dir . --server-url http://<SERVER_B_HOST>:8080 \
    --token <NEW_PAT> --project-id <PROJECT_ID> --ide antigravity --non-interactive
  ```
  *Thao tác trên IDE:* Reload Window / khởi động lại phiên MCP server trong Antigravity để nạp lại `.mcp.json` và `.agents/skills`.

- **Cursor**:
  ```bash
  curl -fsSL http://<SERVER_B_HOST>:8080/client-kit/install.sh | bash -s -- \
    --target-dir . --server-url http://<SERVER_B_HOST>:8080 \
    --token <NEW_PAT> --project-id <PROJECT_ID> --ide cursor --non-interactive
  ```
  *Lưu ý Cursor:* Nếu Cursor đọc cấu hình tại `.cursor/mcp.json`, đồng bộ sang đó: `mkdir -p .cursor && cp .mcp.json .cursor/mcp.json`, sau đó vào **Settings → MCP → Refresh**.

- **Claude Code**:
  ```bash
  curl -fsSL http://<SERVER_B_HOST>:8080/client-kit/install.sh | bash -s -- \
    --target-dir . --server-url http://<SERVER_B_HOST>:8080 \
    --token <NEW_PAT> --project-id <PROJECT_ID> --ide claude --non-interactive
  ```
  *Thao tác trên CLI:* Mở lại `claude` trong thư mục dự án và xác nhận chấp thuận `.mcp.json` project scope (hoặc kiểm tra bằng lệnh `/mcp`).

- **Codex CLI**:
  ```bash
  curl -fsSL http://<SERVER_B_HOST>:8080/client-kit/install.sh | bash -s -- \
    --target-dir . --server-url http://<SERVER_B_HOST>:8080 \
    --token <NEW_PAT> --project-id <PROJECT_ID> --ide codex --non-interactive
  ```
  *Lưu ý Codex:* Codex dùng `~/.codex/config.toml` ưu tiên stdio ổn định. Có thể trỏ trực tiếp sang `projectbrain-mcp-proxy` (xem mục Stdio Proxy bên dưới).

- **VS Code (GitHub Copilot / Cline / Roo Code)**:
  Chạy cài kit chung (`--ide all`), sau đó copy/mapping vào `.vscode/mcp.json` (VS Code dùng khóa `"servers"` thay vì `"mcpServers"`):
  ```json
  {
    "servers": {
      "projectbrain-http": {
        "type": "http",
        "url": "http://<SERVER_B_HOST>:8080/mcp-http",
        "headers": {
          "Authorization": "Bearer <NEW_PAT>",
          "X-PB-Project-Id": "<PROJECT_ID>"
        }
      }
    }
  }
  ```

#### Bước C — Fallback Stdio Proxy siêu ổn định (khi IDE lỗi HTTP/SSE, proxy công ty hoặc TLS tự ký)

Nếu máy Dev không cài full Project-Brain, có thể tải đúng 1 file script proxy zero-heavy-dependency từ Server B (chỉ cần `pip install mcp httpx`):

```bash
mkdir -p ~/.local/bin
curl -fsSL http://<SERVER_B_HOST>:8080/client-kit/mcp-proxy.py -o ~/.local/bin/pb-mcp-proxy.py
chmod +x ~/.local/bin/pb-mcp-proxy.py
```

Cấu hình stdio trong `.mcp.json` (tương thích 100% với mọi IDE):

```json
{
  "mcpServers": {
    "projectbrain": {
      "command": "python3",
      "args": [
        "-m", "projectbrain.main", "mcp-proxy",
        "--url", "http://<SERVER_B_HOST>:8080",
        "--token", "<NEW_PAT>",
        "--transport", "auto",
        "--project-id", "<PROJECT_ID>"
      ]
    }
  }
}
```

#### Bước D — Lệnh kiểm chứng thực tế bắt buộc sau khi cài/cài lại

```bash
python3 -m projectbrain.main mcp-proxy \
  --url http://<SERVER_B_HOST>:8080 \
  --token <NEW_PAT> \
  --transport auto \
  --project-id <PROJECT_ID> \
  --check
```

Kết quả đạt chuẩn phải trả về JSON có `"status": "ok"`, `"transport": "streamable-http"` (hoặc `"sse"`), và danh sách `"tools"` đầy đủ (`tools_count > 40`).

---

### 4.5 Bảng Troubleshooting nhanh Client MCP

| Triệu chứng / Lỗi | Nguyên nhân phổ biến | Cách xử lý chuẩn |
|---|---|---|
| `HTTP 401 Unauthorized` / `403 Forbidden` | Dùng `pb_tok_admin` đã bị xoay, PAT hết hạn/bị thu hồi, hoặc PAT bị giới hạn `allowed_projects` không chứa `<PROJECT_ID>` | Kiểm tra `curl -H "Authorization: Bearer <PAT>" http://<SERVER_B>:8080/auth/verify`. Tạo PAT mới trên Web UI (IAM → API Keys) hoặc `POST /auth/api-keys` rồi cài lại `.mcp.json`. |
| Kết nối SSE bị ngắt sau 60s (`ReadTimeout` / `ClosedResourceError`) | Nginx reverse proxy đang bật `proxy_buffering on` hoặc `proxy_read_timeout` mặc định 60s | Kiểm tra block `location /mcp` và `location /mcp-http` trong Nginx có `proxy_buffering off; proxy_read_timeout 3600s; add_header X-Accel-Buffering no;`. Hoặc chuyển sang `--transport streamable-http`. |
| `HTTP 500: Client kit root (.agents/skills) could not be located.` | Server B khởi chạy từ thư mục không phải gốc repo nên `get_kit_root()` không tìm thấy `.agents/skills` | Thêm `PB_CLIENT_KIT_ROOT=/opt/projectbrain/repo` vào `/opt/projectbrain/.env` và `systemctl restart projectbrain`. |
| Tool chạy được nhưng trả về kết quả rỗng / sai dự án | Lệch `project_id` hoặc `source_id` giữa `.mcp.json` và tên dự án đã ingest trên Server B | Kiểm tra danh sách dự án qua `GET /sources/documents` hoặc `projectbrain_list_sources`, sửa lại `--project-id` / `--source-id` và chạy lại `install.sh`. |
| IDE vẫn hiển thị danh sách tool cũ hoặc báo lỗi kết nối cũ sau khi sửa `.mcp.json` | IDE giữ cache MCP session / process cũ trong RAM | Tắt hoàn toàn cửa sổ IDE (hoặc bấm Restart MCP Server / Reload Window), kiểm tra không còn tiến trình `mcp-proxy` cũ (`pkill -f mcp_proxy`), sau đó chạy `mcp-proxy --check` để xác minh độc lập. |
| Lỗi TLS / Corporate Proxy trên máy Dev | Máy Dev dùng chứng chỉ self-signed hoặc bị `HTTP_PROXY` chặn IP nội bộ | Thêm `--insecure` khi dùng `mcp-proxy`, và đặt `NO_PROXY=localhost,127.0.0.1,<SERVER_B_HOST>` trên máy Dev. |

---

## 5. Đề xuất Model LLM Local chạy trên CPU + 32GB RAM cho Pilot Demo & Bộ KPI xin tài nguyên GPU

### 5.1 Phân bổ Ngân sách RAM thực tế trên Server 32GB (CPU-only)

Trên server **32GB RAM không GPU**, quy tắc sống còn là **TUYỆT ĐỐI KHÔNG để Linux đẩy trọng số model sang Swap** (chỉ cần swap vài GB, tốc độ suy luận CPU sẽ tụt từ 15–20 tok/s xuống < 0.5 tok/s).

| Thành phần hệ thống | RAM tiêu thụ dự kiến | Ghi chú tối ưu |
|---|---|---|
| Linux OS + Kernel Page Cache + Nginx + SSH | ~2.0 – 3.0 GB | Tắt các dịch vụ không cần thiết |
| Project-Brain Server + DB (SQLite/Postgres) + Worker | ~1.5 – 2.5 GB | Đã đặt `MemoryHigh=4G`, `MemoryMax=6G` trong systemd |
| Embedding Model (`bge-m3` hoặc `nomic-embed-text`) | ~0.3 – 1.2 GB | `bge-m3` (~1.2 GB) cho đa ngôn ngữ VI/EN/JA; `nomic-embed-text` (~0.3 GB) nếu ưu tiên nhẹ |
| **Quỹ RAM còn lại an toàn cho LLM + KV Cache** | **~20.0 – 24.0 GB** | Luôn giữ trống ít nhất 2–3 GB headroom cho OS & burst upload |

---

### 5.2 Bảng Đề xuất 3 Tier Model tối ưu (Tiếng Việt + Phân tích Tài liệu + Source Code + Tạo Testcase)

| Tier | Model đề xuất (Ollama tag) | Lượng tử & RAM cần (kèm KV Cache) | Kiến trúc & Tốc độ CPU dự kiến (8–16 core AVX2/AVX-512) | Điểm mạnh & Khi nào nên chọn |
|---|---|---|---|---|
| **Tier 1 — Khuyên dùng số 1 cho Pilot 32GB CPU-only** | **`qwen3:30b-a3b`** | Q4_K_M ~18.5 GB weights; tổng **~21–23 GB RAM** ở `num_ctx 8192` | **MoE (30B tổng / chỉ kích hoạt 3B tham số mỗi token)** → **~15–30 tok/s** trên CPU! | **Đột phá cho CPU-only:** chất lượng hiểu tiếng Việt, đọc SRS, phân tích code & sinh Testcase ngang tầm model dense 14B–32B nhưng tốc độ nhanh gấp 3–4 lần model dense 14B. Lưu ý: giữ `num_ctx 8192` (tối đa `16384`), bật `/no_think` hoặc prompt súc tích khi demo trực tiếp để giảm độ trễ phản hồi đầu tiên (TTFT). |
| **Tier 2 — Cân bằng & An toàn RAM tối đa** | **`qwen2.5:14b-instruct-q4_K_M`** (~9.0 GB) hoặc **`qwen3:14b`** (~9.3 GB) hoặc **`qwen2.5-coder:14b-instruct-q4_K_M`** (~9.0 GB) | Weights ~9.0–9.3 GB; tổng **~11–13 GB RAM** ở `num_ctx 8192–16384` | Dense 14B → **~5–10 tok/s** trên CPU | Chọn khi Server 32GB phải **chạy chung nhiều dịch vụ khác** (PostgreSQL lớn, Docker, CI runner) hoặc cần dư > 15 GB RAM cho nhiều user truy cập đồng thời. Chất lượng phân tích SRS tiếng Việt & tạo Testcase cực kỳ ổn định, ít ảo giác. |
| **Tier 3 — Siêu tốc cho CPU yếu (4–8 core)** | **`qwen3:8b`** (~5.2 GB) hoặc **`qwen2.5:7b-instruct-q4_K_M`** (~4.7 GB) | Weights ~4.7–5.2 GB; tổng **~6.5–9 GB RAM** (mở thoải mái `num_ctx 16384–32768`) | Dense 7B–8B → **~12–25 tok/s** trên CPU | Chọn cho buổi demo tương tác trực tiếp cần tốc độ phản hồi nhanh trên VM CPU thấp (4–8 vCPU) hoặc cần nạp ngữ cảnh dài 16K–32K token. |
| **Embedding khuyến nghị** | **`bge-m3`** (~1.2 GB) *(hoặc `nomic-embed-text` ~0.3 GB)* | ~0.3 – 1.2 GB RAM | Nhanh trên CPU (~20–80 ms/chunk) | **`bge-m3`** dẫn đầu về truy hồi ngữ nghĩa đa ngôn ngữ **Việt – Anh – Nhật**, khớp hoàn hảo với các dự án outsource/enterprise. |

---

### 5.3 Lệnh Pull & Tối ưu Modelfile Ollama cho Server 32GB RAM

```bash
# Kiểm tra số core vật lý để set num_thread hợp lý (thường = số physical cores, KHÔNG nhân 2 hyper-threading)
PHYS_CORES="$(lscpu -p=CORE | grep -v '^#' | sort -u | wc -l)"
echo "Physical CPU cores: ${PHYS_CORES}"

# 1. Pull Embedding
ollama pull bge-m3

# 2. Tạo Modelfile tối ưu cho Tier 1 (qwen3:30b-a3b) — giữ tổng RAM trong vùng 21–23 GB
ollama pull qwen3:30b-a3b
cat > /tmp/Modelfile.tier1 <<EOF
FROM qwen3:30b-a3b
PARAMETER num_ctx 8192
PARAMETER num_thread ${PHYS_CORES}
PARAMETER temperature 0.2
PARAMETER top_p 0.9
SYSTEM "Bạn là trợ lý kỹ thuật Project-Brain chuyên phân tích SRS, mã nguồn và thiết kế Testcase. Trả lời chính xác theo ngữ cảnh được cung cấp, súc tích, có dẫn chứng mã yêu cầu/file nguồn, không suy diễn."
EOF
ollama create qwen3-30b-a3b-pb -f /tmp/Modelfile.tier1

# 3. (Tùy chọn) Tạo thêm Modelfile Tier 2 dự phòng khi cần nhiều RAM trống hơn
ollama pull qwen2.5:14b-instruct-q4_K_M
cat > /tmp/Modelfile.tier2 <<EOF
FROM qwen2.5:14b-instruct-q4_K_M
PARAMETER num_ctx 8192
PARAMETER num_thread ${PHYS_CORES}
PARAMETER temperature 0.2
EOF
ollama create qwen2.5-14b-pb -f /tmp/Modelfile.tier2

rm -f /tmp/Modelfile.tier1 /tmp/Modelfile.tier2

# 4. Benchmark nhanh tốc độ tok/s & mức RAM thực tế
ollama run qwen3-30b-a3b-pb --verbose "Tóm tắt 3 tiêu chí kiểm thử quan trọng nhất cho màn hình đăng nhập có khóa tài khoản sau 5 lần sai."
free -h
```

---

### 5.4 Khung Đánh giá Pilot & Đề xuất Xin Tài nguyên GPU (Business Case cho PM trình Lãnh đạo)

#### A. Kịch bản Demo Pilot 30 phút (trước PM / BA / QC / Lãnh đạo)

| Thời lượng | Nội dung Demo thực tế trên Project-Brain v3.1.0 | Giá trị nghiệp vụ chứng minh |
|---|---|---|
| **00–05 phút** | **Document Versioning & Governance**: Upload SRS v1.0 → sửa và upload SRS v1.1 → xem Diff từng mục yêu cầu, lịch sử phê duyệt & rollback 1 click. | Chấm dứt tình trạng "nhiều bản Word trôi nổi", truy vết chính xác ai đổi requirement nào. |
| **05–12 phút** | **M9 Working Set & Document Scope (10/1000 docs)**: Trong kho hàng trăm tài liệu dự án, dùng Document Discovery lọc ra đúng 8–10 tài liệu thuộc phân hệ Thanh toán và lưu thành Working Set active. | Giải quyết bài toán "nhiễu ngữ cảnh" của RAG truyền thống — AI chỉ đọc đúng phạm vi được phép (kèm phân quyền ACL theo vai trò). |
| **12–19 phút** | **Unified Copilot (Docs + Source Code Graph)**: Đặt câu hỏi chéo giữa SRS và Codebase (ví dụ *"Yêu cầu khóa tài khoản sau 5 lần sai đang được cài đặt ở hàm nào, có sai khác gì với SRS v1.1 không?"*). | Kết hợp đồ thị mã nguồn (Graphify) + tài liệu SRS trong 1 câu trả lời duy nhất, rút ngắn 70% thời gian đọc code/spec cho Dev & BA mới. |
| **19–25 phút** | **Sinh QC Testcase & Đẩy sang UAT**: Từ yêu cầu SRS v1.1 đã diff, dùng Copilot/QC Workbench sinh bộ Testcase (Happy Path, Negative, Boundary), gắn trace về mã REQ, đẩy vào UAT Cycle. | Giảm thời gian thiết kế Testcase thủ công từ hàng giờ xuống vài phút, đảm bảo độ phủ 100% thay đổi mới. |
| **25–30 phút** | **M8 Cơ chế Tự học (Learning Loop & Attribution)**: BA/QC gửi feedback sửa một quy tắc nghiệp vụ ngầm → Admin/PM duyệt thành Learning Rule → hỏi lại Copilot và thấy hệ thống lập tức áp dụng quy tắc mới kèm truy vết người đóng góp. | Tri thức dự án không bị mất khi nhân sự nghỉ việc; hệ thống càng dùng càng thông minh và tuân thủ đúng chuẩn nội bộ công ty. |

#### B. Bảng KPI đo đạc thực tế trên CPU 32GB vs Mục tiêu khi đầu tư GPU

Sử dụng bảng này để ghi nhận số liệu thực đo trong 2 tuần Pilot trên Server B (CPU 32GB), làm bằng chứng định lượng khi trình ngân sách GPU:

| Chỉ số KPI | Cách đo trong Pilot | Ngưỡng thực tế trên CPU 32GB (`qwen3:30b-a3b`) | Mục tiêu khi nâng cấp GPU (1× 24GB–48GB VRAM) | Lợi ích kinh doanh trực tiếp |
|---|---|---|---|---|
| **TTFT** (Time To First Token — thời gian xử lý prompt 4K–8K tokens) | Log `prompt_eval_duration` từ Ollama / thời gian phản hồi UI | 8 – 25 giây | **< 1.0 – 2.5 giây** | Trải nghiệm hỏi đáp tức thì như ChatGPT nội bộ |
| **Tốc độ sinh token** (`eval_rate`) | `ollama run --verbose` / metrics | 15 – 30 tok/s (MoE 3B active) · 5 – 10 tok/s (Dense 14B) | **60 – 140 tok/s** | Rút ngắn 5–10× thời gian chờ đọc kết quả |
| **Thời gian sinh 20 QC Testcases chi tiết** (~2.500 tokens output) | Bấm giờ trên QC Workbench | ~1.5 – 4 phút | **15 – 35 giây** | QC hoàn thành test suite ngay trong buổi grooming |
| **Số người dùng đồng thời ổn định** (Concurrency) | Kiểm thử tải song song (`OLLAMA_NUM_PARALLEL`) | **1 – 2 user** đồng thời (từ user thứ 3 phải xếp hàng) | **8 – 25+ user** đồng thời (với vLLM / Ollama batching) | Phục vụ trọn vẹn nhiều team dự án cùng lúc |
| **Độ dài ngữ cảnh thực dụng** (`num_ctx`) | Cấu hình tối đa không tụt hiệu năng | 8K – 16K tokens | **32K – 128K tokens** | Đọc nguyên bộ SRS + nhiều file mã nguồn lớn trong 1 lượt |
| **Độ chính xác / Tỷ lệ dùng được ngay** (Acceptance Rate của BA/QC) | % Testcase / câu trả lời được BA/QC chấp nhận không cần viết lại | Mục tiêu Pilot **≥ 70%** | **≥ 85–90%** (chạy model lớn hơn + context sâu hơn) | Đo ROI quy đổi thẳng sang giờ công tiết kiệm (man-hours/tháng) |

#### C. Đề xuất Cấu hình GPU theo Ngân sách (Lộ trình nâng cấp sau Pilot)

| Mức đầu tư | Phần cứng GPU đề xuất | Model chạy mượt trên GPU | Quy mô phục vụ phù hợp |
|---|---|---|---|
| **Mức 1 — Tiết kiệm / Team Pilot mở rộng (5–20 người)** | **1× NVIDIA RTX 3090 / RTX 4090 24GB** (hoặc Cloud/Server **1× NVIDIA L4 24GB**) + 64GB System RAM | `qwen3:30b-a3b` (Q4_K_M full VRAM, `num_ctx 32K`) hoặc `qwen2.5-coder:32b` (Q4_K_M) + `bge-m3` | 1–2 dự án trọng điểm, tốc độ cực nhanh (~80–120 tok/s), chi phí đầu tư thấp nhất, hoàn vốn nhanh. |
| **Mức 2 — Doanh nghiệp / Đa phòng ban (20–80+ người)** | **1× NVIDIA L40S 48GB** hoặc **1× A100 80GB** (hoặc **2× RTX 4090 / L4 24GB**) + vLLM (`PB_LOCAL_AI_URL`) + PostgreSQL | `Qwen3-32B` / `Qwen3-30B-A3B` FP8/AWQ qua **vLLM Continuous Batching** (`num_ctx 64K–128K`) + Vision OCR GPU | Phục vụ nhiều team BA/Dev/QC/PM song song, độ trễ thấp ổn định giờ cao điểm, sẵn sàng tích hợp CI/CD tự động review & sinh test. |

> [!TIP]
> **Mẹo trình bày Business Case:** Trong báo cáo tổng kết Pilot, chỉ cần giữ nguyên **chất lượng & quy trình đã chứng minh thành công trên CPU 32GB** (Acceptance Rate ≥ 70%, Working Set đúng phạm vi, Learning Loop hoạt động), sau đó chỉ ra nút thắt duy nhất khi nhân rộng toàn công ty là **Concurrency (chỉ 1–2 user cùng lúc) và TTFT trên CPU** — đây là luận điểm thuyết phục nhất để ban lãnh đạo phê duyệt nâng cấp GPU L4 / RTX 4090 / L40S.
