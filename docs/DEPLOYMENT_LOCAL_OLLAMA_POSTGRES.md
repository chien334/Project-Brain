# Hướng dẫn Cài đặt & Vận hành Production: Local Ollama MoE + PostgreSQL 16 (`pgvector` + `pg_trgm`) cho Project-Brain v3.2.0

Tài liệu này hướng dẫn từng bước triển khai **Project-Brain v3.2.0** ở chế độ production nội bộ (Local-first, không rò rỉ dữ liệu ra ngoài) với **PostgreSQL 16 (`pgvector` + `pg_trgm`)** và **Ollama MoE (`qwen3.5:35b-a3b` + `bge-m3`)** trên máy chủ **32 GB RAM** (CPU-only hoặc có GPU).

> **Quy tắc bảo mật:** Tất cả mật khẩu, token và chuỗi kết nối trong tài liệu này sử dụng placeholder như `<CHANGE_ME_STRONG_PASSWORD>`, `<YOUR_API_TOKEN>`. Tuyệt đối **không** commit mật khẩu thật hoặc file `.env` lên Git.

---

## Mục lục

1. [Bảng định cỡ phần cứng (Hardware Sizing)](#1-bảng-định-cỡ-phần-cứng-hardware-sizing)
2. [Bước 1: Cài đặt & Tối ưu Ollama (`systemd --user` + Modelfile)](#2-bước-1-cài-đặt--tối-ưu-ollama-systemd---user--modelfile)
3. [Bước 2: Khởi chạy PostgreSQL 16 + `pgvector` + `pg_trgm` (Docker Compose)](#3-bước-2-khởi-chạy-postgresql-16--pgvector--pg_trgm-docker-compose)
4. [Bước 3: Cài đặt Project-Brain bằng `uv` & Cấu hình `.env` v3.2.0](#4-bước-3-cài-đặt-project-brain-bằng-uv--cấu-hình-env-v320)
5. [Bước 4: Thiết lập `projectbrain.service` & Vận hành hằng ngày](#5-bước-4-thiết-lập-projectbrainservice--vận-hành-hằng-ngày)

---

## 1. Bảng định cỡ phần cứng (Hardware Sizing)

Mô hình **`qwen3.5:35b-a3b`** sử dụng kiến trúc **Mixture-of-Experts (MoE)** (tổng ~35B tham số nhưng chỉ kích hoạt ~3B tham số mỗi token), cho phép chạy trực tiếp trên **CPU + 32 GB RAM** với tốc độ thực tế **~7–10 tok/s** khi cấu hình đúng luồng và KV cache.

| Cấu hình mục tiêu | CPU / GPU | RAM / VRAM | Dung lượng ổ đĩa | Tải mô hình khuyến nghị | Tốc độ thực tế kỳ vọng |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Tối thiểu (CPU-only Pilot / Team 3–10 người)** | 8–16 vCPU (AVX2/AVX-512) | **32 GB RAM** (khuyến nghị bật swap 8–16 GB dự phòng) | 60 GB trống | `qwen3.5:35b-a3b` (Q4_K_M ~20–22 GB) + `bge-m3` (~1.2 GB) | **~7–10 tok/s** (TTFT ~25–45s khi `PB_OLLAMA_THINK=false`) |
| **Khuyến nghị tăng tốc (Hybrid / GPU 24 GB)** | 12–16 vCPU + 1× GPU 24 GB VRAM (RTX 3090/4090/L4) | 32–64 GB System RAM + 24 GB VRAM | 80 GB NVMe | `qwen3.5-35b-a3b-pb` offload full VRAM + `bge-m3` | **~60–110 tok/s** |
| **Chạy cùng Postgres + OCR Offline** | 16 vCPU | 32 GB RAM *(phân bổ: Ollama ~22 GB, PostgreSQL ~2 GB, Project-Brain + RapidOCR ~2 GB, OS ~4 GB)* | 100 GB NVMe | `qwen3.5-35b-a3b-pb` + `bge-m3` + `ocr-onnx` | Ổn định với `OLLAMA_NUM_PARALLEL=1` |

> **Lưu ý trên máy 32 GB RAM:** Luôn đặt `OLLAMA_NUM_PARALLEL=1` để Ollama không nhân đôi vùng nhớ KV cache khi có nhiều request đồng thời, tránh tràn RAM vào swap làm tụt tốc độ.

---

## 2. Bước 1: Cài đặt & Tối ưu Ollama (`systemd --user` + Modelfile)

### 2.1 Cài đặt Ollama và tải model gốc

```bash
# Cài đặt Ollama
curl -fsSL https://ollama.com/install.sh | sh

# Kéo model MoE và model embedding đa ngôn ngữ (Việt / Anh)
ollama pull qwen3.5:35b-a3b
ollama pull bge-m3
```

### 2.2 Cấu hình `systemd --user` cho Ollama

Tạo hoặc chỉnh sửa unit `systemd --user` để chạy Ollama ổn định dưới quyền user hiện tại (không cần chỉnh service hệ thống toàn cục nếu triển khai user-space):

```bash
mkdir -p ~/.config/systemd/user/ollama.service.d
```

Lấy đường dẫn binary `ollama` (`which ollama`, thường là `/usr/local/bin/ollama`), tạo file `~/.config/systemd/user/ollama.service`:

```ini
[Unit]
Description=Ollama Local LLM Service (User)
After=network-online.target

[Service]
ExecStart=/usr/local/bin/ollama serve
Restart=always
RestartSec=3

# Tối ưu cho CPU 32GB RAM + MoE
Environment="OLLAMA_HOST=127.0.0.1:11434"
Environment="OLLAMA_NUM_THREADS=12"
Environment="OLLAMA_FLASH_ATTENTION=1"
Environment="OLLAMA_KV_CACHE_TYPE=q8_0"
Environment="OLLAMA_NUM_PARALLEL=1"
Environment="OLLAMA_MAX_LOADED_MODELS=2"
Environment="OLLAMA_KEEP_ALIVE=15m"

[Install]
WantedBy=default.target
```

> **Giải thích các cờ hiệu năng:**
> - `OLLAMA_NUM_THREADS`: Đặt bằng số **physical cores** của CPU (thường `8`–`16`; tránh đặt quá số nhân vật lý gây tranh chấp cache).
> - `OLLAMA_FLASH_ATTENTION=1`: Giảm bộ nhớ attention và tăng tốc độ xử lý context dài.
> - `OLLAMA_KV_CACHE_TYPE=q8_0`: Lượng tử hóa KV cache xuống 8-bit, tiết kiệm gần 50% RAM cho context so với FP16.
> - `OLLAMA_NUM_PARALLEL=1`: Giữ đúng 1 slot xử lý song song trên máy 32 GB RAM để tránh OOM.

Kích hoạt service:

```bash
systemctl --user daemon-reload
systemctl --user enable --now ollama
systemctl --user status ollama
```

### 2.3 Tạo Modelfile tối ưu (`qwen3.5-35b-a3b-pb`)

Tạo file `Modelfile.qwen35-pb` giới hạn cửa sổ ngữ cảnh an toàn (`num_ctx 8192`) và thông số sinh gọn:

```dockerfile
FROM qwen3.5:35b-a3b

# Giới hạn context vừa đủ cho RAG Budgeter (4000 chars) + prompt hệ thống
PARAMETER num_ctx 8192
PARAMETER temperature 0.2
PARAMETER top_p 0.9
PARAMETER repeat_penalty 1.08
```

Biên dịch model tùy biến:

```bash
ollama create qwen3.5-35b-a3b-pb -f Modelfile.qwen35-pb
ollama list
```

---

## 3. Bước 2: Khởi chạy PostgreSQL 16 + `pgvector` + `pg_trgm` (Docker Compose)

Project-Brain v3.2.0 sử dụng **PostgreSQL 16** với:
- **`vector` (`pgvector`)**: lưu trữ và truy hồi vector embedding cho HSG Silent Background RAG.
- **`pg_trgm`**: tăng tốc tìm kiếm chuỗi con (substring/ILIKE) trên hàng chục nghìn symbol CodeGraph AST.

### 3.1 Tạo thư mục & script khởi tạo extension `01-extensions.sql`

```bash
mkdir -p ~/pb-postgres/initdb
```

Tạo `~/pb-postgres/initdb/01-extensions.sql`:

```sql
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
```

### 3.2 Tạo `~/pb-postgres/docker-compose.postgres.yml`

```yaml
services:
  postgres:
    image: pgvector/pgvector:pg16
    container_name: projectbrain-pg16
    restart: unless-stopped
    ports:
      - "127.0.0.1:5432:5432"
    environment:
      POSTGRES_USER: projectbrain
      POSTGRES_PASSWORD: <CHANGE_ME_STRONG_PASSWORD>
      POSTGRES_DB: projectbrain_master
    volumes:
      - pgdata:/var/lib/postgresql/data
      - ./initdb:/docker-entrypoint-initdb.d:ro
    command:
      - "postgres"
      - "-c"
      - "shared_buffers=512MB"
      - "-c"
      - "effective_cache_size=1536MB"
      - "-c"
      - "work_mem=16MB"
      - "-c"
      - "max_connections=100"
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U projectbrain -d projectbrain_master"]
      interval: 10s
      timeout: 5s
      retries: 5

volumes:
  pgdata:
```

Khởi chạy container và kiểm tra extension:

```bash
cd ~/pb-postgres
docker compose -f docker-compose.postgres.yml up -d
docker exec -it projectbrain-pg16 psql -U projectbrain -d projectbrain_master -c "\dx"
```

Kết quả phải hiển thị đủ `vector` và `pg_trgm`.

> **Lưu ý Multi-DB:** Khi `PB_MULTI_DB_ENABLED=true`, user `projectbrain` trong PostgreSQL là superuser/owner của cluster container trên nên Project-Brain có thể tự tạo DB vật lý riêng cho từng project (`CREATE DATABASE pb_proj_<slug>_<hash8>`) và tự cài extension trong DB mới.

---

## 4. Bước 3: Cài đặt Project-Brain bằng `uv` & Cấu hình `.env` v3.2.0

### 4.1 Cài đặt môi trường Python 3.12 cô lập bằng `uv`

Tuyệt đối **không** dùng `pip install` global để tránh xung đột gói hệ thống.

```bash
cd /path/to/Project-Brain

# Cài uv nếu chưa có: curl -LsSf https://astral.sh/uv/install.sh | sh
uv venv .venv --python 3.12
source .venv/bin/activate

# Cài đặt Project-Brain kèm RapidOCR ONNX CPU nhẹ, không cần GPU
uv pip install -e ".[ocr-onnx]"
```

### 4.2 Cấu hình `.env` (`chmod 600 .env`)

Tạo file `.env` tại thư mục gốc `Project-Brain/.env` (thay toàn bộ placeholder `<...>` trước khi chạy):

```dotenv
# === Security & Auth ===
PB_REQUIRE_REST_AUTH=true
PB_ADMIN_PASSWORD=<CHANGE_ME_STRONG_PASSWORD>
PB_CORS_ORIGINS=http://localhost:8080,http://127.0.0.1:8080

# === PostgreSQL 16 Multi-DB Backend ===
PB_METADATA_BACKEND=postgres
OM_METADATA_BACKEND=postgres
PB_MULTI_DB_ENABLED=true
PB_DB_URL=postgresql://projectbrain:<CHANGE_ME_STRONG_PASSWORD>@127.0.0.1:5432/projectbrain_master
OM_DB_URL=postgresql://projectbrain:<CHANGE_ME_STRONG_PASSWORD>@127.0.0.1:5432/projectbrain_master

# === v3.2.0 Two-Layer Isolation (CodeGraph AST vs Silent Background RAG) ===
PB_DOC_SYNC_GRAPHIFY=false
PB_SILENT_RAG=true

# === Local Ollama MoE & Embedding ===
OLLAMA_URL=http://127.0.0.1:11434
OM_OLLAMA_MODEL=qwen3.5-35b-a3b-pb
OM_EMBED_KIND=ollama
PB_OLLAMA_EMBEDDING_MODEL=bge-m3

# === v3.2.0 Local MoE Latency & Context Budgeting ===
PB_OLLAMA_THINK=false
PB_RAG_MAX_MEM_CHARS=750
PB_RAG_MAX_CONTEXT_CHARS=4000
PB_OLLAMA_MAX_TOKENS=1800
PB_OLLAMA_TIMEOUT=360
PB_GRAPHIFY_SYNC_TIMEOUT=300
```

Bảo vệ quyền đọc file `.env`:

```bash
chmod 600 /path/to/Project-Brain/.env
```

### 4.3 Bảng giải thích toàn bộ biến môi trường trọng yếu v3.2.0

| Biến môi trường | Giá trị khuyến nghị | Ý nghĩa & Tác động vận hành |
| :--- | :--- | :--- |
| `PB_DOC_SYNC_GRAPHIFY` | `false` | Tắt đồng bộ node tài liệu vào đồ thị CodeGraph AST (`pb_root.nodes`), giữ CodeGraph thuần túy chỉ chứa mã nguồn; tài liệu vẫn vào Document Hub + Vector Store bình thường. |
| `PB_SILENT_RAG` | `true` | Kích hoạt chế độ **Silent Background RAG**: ẩn raw chunk/vector score trên Copilot UI và chỉ thị prompt không nhắc thuật ngữ RAG nội bộ. |
| `PB_OLLAMA_THINK` | `false` | Tắt pha suy luận ẩn (`thinking`) trên model hybrid-thinking (như Qwen 3.5) để giảm mạnh thời gian chờ token đầu tiên (TTFT) trên CPU. |
| `PB_RAG_MAX_MEM_CHARS` | `750` | Giới hạn số ký tự tối đa mỗi đoạn tài liệu trích xuất đưa vào ngữ cảnh prompt. |
| `PB_RAG_MAX_CONTEXT_CHARS` | `4000` | Tổng ngân sách ký tự RAG tối đa cho mỗi lượt gọi LLM — giữ prompt gọn để vừa `num_ctx 8192` và không làm chậm prefill trên CPU. |
| `PB_OLLAMA_MAX_TOKENS` | `1800` | Giới hạn số token sinh ra mỗi lượt, tránh câu trả lời quá dài chiếm giữ slot CPU hàng chục phút. |
| `PB_OLLAMA_TIMEOUT` | `360` | Thời gian chờ tối đa (giây) cho một request tới Ollama (6 phút — phù hợp với bài toán sinh spec/testcase nặng trên CPU). |
| `PB_GRAPHIFY_SYNC_TIMEOUT` | `300` | Timeout (giây) cho tác vụ đồng bộ `graphify-sync` từ CLI lên server đối với repo lớn (50K+ symbols). |
| `PB_REQUIRE_REST_AUTH` | `true` | Bắt buộc xác thực RBAC trên toàn bộ REST API và Web UI (chỉ cho phép truy cập ẩn danh các endpoint công khai như `/health`). |

---

## 5. Bước 4: Thiết lập `projectbrain.service` & Vận hành hằng ngày

### 5.1 Tạo `systemd --user` service cho Project-Brain

Tạo file `~/.config/systemd/user/projectbrain.service` (thay `/path/to/Project-Brain` bằng đường dẫn tuyệt đối thực tế):

```ini
[Unit]
Description=Project-Brain v3.2.0 Server (FastAPI + MCP)
After=network-online.target ollama.service
Wants=ollama.service

[Service]
Type=simple
WorkingDirectory=/path/to/Project-Brain
EnvironmentFile=/path/to/Project-Brain/.env
ExecStart=/path/to/Project-Brain/.venv/bin/python -m projectbrain.main serve
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
```

Bật service và cho phép `systemd --user` chạy ngay cả khi bạn thoát SSH (`linger`):

```bash
loginctl enable-linger "$USER"
systemctl --user daemon-reload
systemctl --user enable --now projectbrain
systemctl --user status projectbrain
```

### 5.2 Lệnh kiểm tra sức khỏe (`/health` & `/pm/ai-settings`)

```bash
# 1. Kiểm tra API Server sống
curl -s http://127.0.0.1:8080/health
# Kỳ vọng: {"status":"ok","service":"projectbrain-py"}

# 2. Kiểm tra cấu hình AI & trạng thái probe Ollama (cần API Token sau khi đã rotate)
curl -s -H "Authorization: Bearer <YOUR_API_TOKEN>" \
  "http://127.0.0.1:8080/pm/ai-settings?probe_ollama=true" | python3 -m json.tool
```

### 5.3 Tạm dừng / Bật lại Ollama để giải phóng ~22 GB RAM

Khi cần dùng toàn bộ 32 GB RAM cho tác vụ khác (build nặng, chạy container khác) mà vẫn muốn giữ Web UI đọc CodeGraph/Document Hub hoạt động:

```bash
# Giải phóng RAM bằng cách dừng Ollama (Project-Brain vẫn chạy bình thường)
systemctl --user stop ollama

# Khi cần dùng lại AI Copilot / Synthesis / Testcase Generator:
systemctl --user start ollama
```

### 5.4 Backup PostgreSQL định kỳ

Sao lưu toàn bộ cluster PostgreSQL (bao gồm Master DB + các Project DB `pb_proj_*`) bằng `pg_dumpall`:

```bash
mkdir -p ~/pb-backups
docker exec projectbrain-pg16 pg_dumpall -U projectbrain \
  | gzip > ~/pb-backups/projectbrain_pg16_$(date +%Y%m%d_%H%M%S).sql.gz
```

*(Khuyến nghị đặt cron chạy hằng đêm và giữ bản sao lưu theo chính sách lưu trữ nội bộ).*

### 5.5 Chạy test hồi quy an toàn ở chế độ SQLite cô lập

Khi cập nhật mã nguồn Project-Brain và muốn kiểm thử hồi quy mà **không chạm vào dữ liệu PostgreSQL production**, luôn ép biến môi trường sang SQLite cô lập trước khi gọi `.venv/bin/pytest`:

```bash
cd /path/to/Project-Brain
OM_METADATA_BACKEND=sqlite PB_METADATA_BACKEND=sqlite PB_DB_URL= OM_DB_URL= \
  .venv/bin/pytest tests/test_ba_llm_extract_and_blind_spots.py tests/test_qc_sanity_validator.py -q
```

---

## 6. Đóng gói Full Bộ Docker Production & Nén ZIP trên Windows

Để triển khai trọn bộ qua Docker (5 image: `pgvector/pgvector:pg16`, `ollama/ollama:latest`, `projectbrain-app:3.2.0` từ `python:3.12-slim`, `nginx:1.27-alpine`, `prodrigestivill/postgres-backup-local:16-alpine`):

- Cấu hình Compose trọn bộ: `docker-compose.prod.yml`, `Dockerfile`, `nginx/default.conf`, `.env.prod.example`.
- Trên máy Windows (đã bật Docker Desktop), chạy script có sẵn để pull/build, export `.tar` và nén thành `projectbrain-prod-docker.zip`:

```powershell
.\scripts\pack_docker_windows.ps1
```

Sau khi giải nén `projectbrain-prod-docker.zip` trên máy đích, sửa `.env` (`POSTGRES_PASSWORD` & `PB_SECRET_KEY`) rồi chạy `restore_and_start.ps1` (hoặc `docker load -i projectbrain-images.tar` + `docker compose -f docker-compose.prod.yml up -d`).
