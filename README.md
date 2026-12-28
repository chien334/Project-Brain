# Project-Brain GES (Dedicated ODC Local AI Ecosystem)

[![Branch develop-ges](https://img.shields.io/badge/Branch-develop--ges-0EA5E9)](pyproject.toml)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![FastAPI REST & SSE](https://img.shields.io/badge/FastAPI-REST%20%26%20SSE-009688?logo=fastapi&logoColor=white)](src/projectbrain/server/api.py)
[![MCP 66 Tools](https://img.shields.io/badge/MCP-66%20Catalog%20Tools-6366F1)](src/projectbrain/gateway/role_catalog.py)
[![Air-Gap Local ODC](https://img.shields.io/badge/ODC-Air--Gap%20Ready-10B981)](deploy/ges/README.md)

**Dedicated Per-Project ODC Server: Local AI Gateway + CodeGraph/Docs Knowledge Base + Dynamic Client Workflows + Unified Hierarchical IAM.**

Project-Brain GES biến một máy chủ Ubuntu nội bộ (`:8090`) thành trung tâm AI khép kín (air-gapped) cho từng dự án ODC — kết nối an toàn tới **Mac Mini Local LLM Server** qua LAN, lập chỉ mục mã nguồn & tài liệu theo **11 nhóm SDLC/ODC**, điều phối **Workflows tự động chạy outbound trên máy Windows nhân viên (`pb_runner`)**, và quản trị tập trung **10 Role Presets × 66 MCP tools** cùng **4 lean `pb-*` skills** cho CodeVista CLI.

> **Cô lập tuyệt đối (Parallel Option A):** Triển khai trên cổng `:8090` với Master DB `projectbrain_ges` và prefix tenant DB `pb_ges_proj_*` — không chạm tới instance `:8080` hay dữ liệu `projectbrain` / `pb_proj_*` hiện hữu.

---

## Sơ Đồ Kiến Trúc Hệ Sinh Thái Cục Bộ

```mermaid
flowchart LR
    subgraph Clients["ODC Workstations & Web UI"]
        CV["CodeVista CLI v2.4.5\n(4 pb-* HTTP Skills)"]
        IDE["Cursor / Claude / Antigravity\n(MCP Proxy & Client-Kit)"]
        WIN["Windows pb_runner\n(Outbound WS / Long-Poll)"]
        UI["Web Console (:8090)\n(/app/* Air-Gap SPA)"]
    end

    subgraph Edge["Project-Brain GES Server (Ubuntu :8090)"]
        NGX["Optional Nginx TLS Proxy\n(LAN CIDR + No-Query Log)"]
        API["FastAPI + FastMCP Server\n(/v1 · /mcp-http · /graphify · /workflows)"]
        GW["Local ODC LLM Gateway\n(Queue · DLP · Distiller · 64k Compactor)"]
        IAM["Unified Hierarchical IAM\n(10 Presets · 66 MCP Tools · Auth Policy)"]
        WF["Dynamic Workflow Engine\n(Task Leases · Kill Switch · M8 v2)"]
    end

    subgraph Data["Storage & Local Compute (LAN Only)"]
        PG["PostgreSQL 16 (projectbrain_ges)\n+ Tenant DBs (pb_ges_proj_*)"]
        FS["Scoped Workspace Roots\n(Fail-Closed PB_PROJECT_WORKSPACE_ROOT)"]
        MAC["Mac Mini LM Server\n(LAN :8082/v1 or :1234/v1 · pf Firewall)"]
    end

    CV -->|"/v1 + /mcp-http + /client-kit/skills/"| NGX
    IDE -->|"/mcp-http / /mcp/sse"| NGX
    WIN -->|"Outbound /ws/clients/connect"| NGX
    UI -->|"REST + SSE"| NGX
    NGX --> API
    API --> GW
    API --> IAM
    API --> WF
    GW -->|"Fair Queue + KV Cache Tracking"| MAC
    API --> PG
    API --> FS
    WF --> PG
```

---

## Các Năng Lực Cốt Lõi (`develop-ges`)

### 1. Local ODC LLM Gateway (`/v1`)
- **OpenAI-compatible proxy** trỏ tới Mac Mini LM Server nội bộ (`PB_ODC_LOCAL_ONLY=true`), khóa chặn upstream công cộng & connector ngoài (Google Drive, v.v.).
- **Queue & Anti-Spam đa tầng:** `FairConcurrencyQueue` chạy đơn event loop (`--workers 1`), cấu hình đồng bộ trên 3 tầng (`gateway_upstreams`, `project_policies`, `user_llm_policies`).
- **Bảo mật DLP & Quyền riêng tư:** chặn secret đầu vào (`PB_GATEWAY_BLOCK_SECRETS=true`), nhật ký `metadata_only` (`PB_GATEWAY_AUDIT_MODE=metadata_only`, `PB_AUDIT_RETENTION_DAYS=30`), log không ghi query string (`--no-access-log`).
- **Smart Context Distiller (4 giai đoạn, thuần CPU, 0 lệnh LLM phụ)** chạy sau DLP và trước **64k safety-net compactor**:
  - Hỗ trợ 4 profile: `off` (mặc định trong code, giữ prefix KV-cache đơn điệu trên Mac Mini 48GB), `balanced` (`~24,000` tok), `weak_local` (`~12,000` tok cho máy 8–16GB/24GB VRAM; alias `low_vram`), và `custom` (`4,000–60,000` tok).
  - Stage 0 (xóa ANSI/CR/log lặp/`<think>` cũ) → Stage 1 (dedup `read_file`/tool trùng, giữ HEAD) → Stage 2 (cắt ngữ cảnh cũ giữ tail) → Stage 3 tùy chọn (`Auto-Enrich` từ KB, ACL+DLP-safe, mặc định `false`).
- **Theo dõi KV/Prompt `cached_tokens` & Dashboard ROI:** 6 cột telemetry cộng thêm trên `gateway_audit_logs` (`context_profile`, `context_tokens_before`, `context_tokens_after`, `context_deduped_tools`, `context_enriched`, `cached_tokens`), hiển thị trực quan **Per-Project & Per-User Token Savings + Daily Cap** tại [`/app/admin/audit?tab=usage`](docs/guides/project-brain-gateway-and-mcp-roi-guide.md#51-ý-nghĩa-các-cột-tại-appadminaudittabusage) (API: `GET /audit/token-savings`).

### 2. Live Graph Builder (`/app/graph/explorer`)
- **Fail-Closed Server Source Picker:** Chỉ duyệt các root được khai báo tường minh qua `PB_PROJECT_WORKSPACE_ROOT` (+ tùy chọn `PB_EXTRA_WORKSPACE_ROOTS`). Rỗng/không hợp lệ trả `503 workspace_root_unconfigured` — **không có fallback `cwd`**.
- **Dry-Run Preview:** Xem trước cấu trúc đồ thị bị giới hạn an toàn bởi `PB_GRAPH_PREVIEW_MAX_NODES` (`300`, clamp `50–350`) và `PB_GRAPH_PREVIEW_MAX_EDGES` (`500`, clamp `50–599` dưới `MAX_VIS_EDGES=600`).
- **5-Phase Live SSE Build:** Khóa song song `PB_MAX_CONCURRENT_GRAPH_BUILDS=2` (clamp `1–8`), khóa đơn theo repo (`409 build_lock_conflict`), stream tiến độ thời gian thực qua `GET /graphify/build-jobs/{job_id}/stream`.
- **Offline Zero-Jitter Visualization:** Render bằng `vis.Network` hoàn toàn offline (zero CDN).

### 3. 11-Group SDLC/ODC Document Taxonomy (`/app/docs`)
- **11 nhóm chuẩn & `36+1` `doc_role`** (`36` vai trò chính tắc + alias `spec` → `tech_spec`), bao gồm **`10-client-qa`** chuyên biệt cho Q&A & Clarification Log với khách hàng (`qa_log`, `clarification`, `client_decision`).
- **Dual Virtual + Physical Folder Scaffolding:** Đồng bộ cây thư mục ảo (`project_doc_folders`) và thư mục vật lý trên disk cho từng dự án.
- **Fail-Closed 2-Column Server Document Picker:** Chọn & nhập tài liệu trực tiếp từ server root với **Auto-Classify** thông minh theo đường dẫn/tên file và kiểm tra thay đổi bằng **SHA-256 sync** (bỏ qua file không đổi).

### 4. Unified Hierarchical IAM (`/app/pm/team`)
- **10 Role Presets** (`admin`, `pm`, `tech_lead`, `ba`, `developer`, `dev_fe`, `dev_be`, `qc`, `trainee`, `auditor`) liên kết chặt với **`MCP_TOOL_CATALOG` (66 MCP tools)**.
- **Per-User Custom Capability Overrides:** Tùy chỉnh quyền riêng trên từng thành viên (`docs:import_server`, `docs:manage_folders`, `graph:build`, `workflow:*`) với nút *Đặt lại theo Role mặc định* / *Đặt lại MCP về mặc định vai trò*.
- **PM Non-Escalation:** PM không thể tự nâng quyền vượt trần vai trò của mình hoặc chỉnh sửa quyền `admin`.
- **Global Auth Policy tập trung:** Hợp nhất tại `/app/admin/audit?tab=policy` — màn hình legacy **`Identity RBAC (cũ)`** đã được loại bỏ hoàn toàn và tự động chuyển hướng sang `/app/pm/team`.

### 5. Dynamic Client-Delegated Workflows (`/app/workflows`)
- **Air-Gap Zero-CDN Visual Drag-and-Drop Studio** thiết kế DAG tác vụ trực quan mà không phụ thuộc CDN bên ngoài.
- **Windows-First Outbound `pb_runner`:** Kết nối **chỉ outbound** (không mở cổng inbound trên máy trạm), ưu tiên WebSocket `/ws/clients/connect` kèm dự phòng HTTP Long-Poll (`/workflows/clients/{client_id}/poll`), profile Chrome riêng `%LOCALAPPDATA%\PB-Chrome-Profile` (không bao giờ tắt Chrome cá nhân), và **Kill Switch `< 2s` server-side / `< 500ms` đóng browser cục bộ** (tín hiệu WS `< 20ms`, ngân sách tổng `PB_WF_KILL_SWITCH_TIMEOUT_MS=2000`).
- **Approvals Inbox (Two-Person Gate):** Phê duyệt 2 người cho các bước rủi ro cao (`PB_WF_REQUIRE_TWO_PERSON_APPROVAL=true` hoặc bật per-node).
- **Encrypted Session Vault (`pbenc:v1:`):** Tùy chọn Phase 4 (`PB_WF_ENABLE_SESSION_VAULT=false` mặc định; mã hóa bằng `PB_SECRET_KEY`).
- **M8 v2 Living Pitfalls Loop:** Tự ghi nhận sai lầm/bài học (`projectbrain_report_mistake` → `projectbrain_get_project_pitfalls` & `GET /learning/pitfalls-page`) để ngăn lặp lỗi ở các lần chạy sau.

### 6. Lean ODC Client Skills & CodeVista Integration
- **4 Lean `pb-*` Skills (~780–870 tokens/skill, TB `~800` tokens):**
  - `/pb-investigate` — điều tra bug, call flow, blast radius & M8 pitfalls.
  - `/pb-code-and-test` — đối chiếu spec/code, đề xuất patch tối thiểu & ma trận test 5 nhóm.
  - `/pb-review-r1` — review vòng 1 từ `git diff` (P0/P1/P2, DLP/RBAC, cross-source drift).
  - `/pb-estimate` — phân tích kỹ thuật & bảng WBS theo PERT bám sát repo thật.
- **Native CodeVista HTTP Skill Feed (`/client-kit/skills/index.json`):** Mặc định `profile=lean` chỉ trả đúng 4 skill `pb-*`, loại bỏ hoàn toàn 26 skill vendor cũ (binary `codevista v2.4.5` build từ `code-ges-gen` giảm `-1.01 MB`, `workflows.profile = "off"`).
- **Compact MCP Payload Guard (`PB_MCP_MAX_RESPONSE_CHARS=10000`):** Nén payload MCP mặc định từ `51,343` chars xuống `<= 10,000` chars (`query_codegraph`: `6,482` chars, `-87.4%`; `cross_source_impact`: `7,862` chars, `-84.7%`).

---

## Kết Quả Kiểm Chứng Thực Tế (Live ROI Summary)

![Project-Brain Gateway & MCP ROI Comparison](docs/reports/charts/gateway_and_mcp_roi_comparison.png)

*Tất cả số liệu dưới đây đo trực tiếp ngày `2026-12-22 UTC` trên Ubuntu Gateway `<SERVER_IP>:8090`, upstream Mac Mini M5 Pro 48GB (`ges-coder-fast` / `qwen4-coding`), trên một dự án multi-source kiểm thử nội bộ (`my-project`):*

| Hạng mục kiểm chứng | Chỉ số chính | Kết quả thực tế | Báo cáo gốc |
| :--- | :--- | :--- | :--- |
| **Gateway Smart Context (`weak_local`, ~12k)** | Token Turn 1 / Speedup / Turn-2 KV Cache | **`-63.2%`** tokens (`27,430 → 10,093`) · **`2.32x`** faster (`37.3s → 16.1s`) · **`99.6%`** Turn-2 cache hit (`819.6 ms`) · mật độ KV `2.69x` | [gateway_ab_benchmark_report.md](docs/reports/gateway_ab_benchmark_report.md) |
| **Gateway Smart Context (`balanced`, ~24k)** | Token Turn 1 / Speedup / Turn-2 KV Cache | **`-53.6%`** tokens (`27,430 → 12,725`) · **`1.90x`** faster (`37.3s → 19.6s`) · **`99.7%`** Turn-2 cache hit (`840.5 ms`) · mật độ KV `2.14x` | [gateway_ab_benchmark_report.md](docs/reports/gateway_ab_benchmark_report.md) |
| **MCP KB Pipeline vs Direct Raw (S1–S3)** | Token tổng / E2E Speedup / Độ chính xác | **`-88.9%`** tokens (`72,146 → 8,038`) · **`2.98x`** faster (`201.8s → 67.7s`) · **`100%`** accuracy (`18/18` vs `13/18`) | [project-brain-gateway-and-mcp-roi-guide.md](docs/guides/project-brain-gateway-and-mcp-roi-guide.md) |
| **4 Lean ODC Skills (Run 2 Post-Fix)** | Điểm Rubric TB / MCP / Lỗi `403` | **`97.5%`** avg (`UC1 9/9`, `UC2 12/12`, `UC3 10/10` bắt `3/3` lỗi, `UC4 9/10`) · `25/25` calls · **`0`×`403`** | *(nội bộ — đã gỡ raw pilot dump)* |
| **2-CLI Concurrent Load Test (`O-02` Post-Opt)** | Dual-Slot / Queue Wait / MCP Compact | **`2/2`** dual-slot unlocked (`80/104 = 76.9%` mẫu) · **`-80.5%`** queue wait (`279.3s → 54.6s`) · **`0`×cooldown `429`** · **`-87.4%`** `query_codegraph` payload | *(nội bộ — đã gỡ raw pilot dump)* |

---

## Cài Đặt Nhanh (Quick Start)

### 1. Chạy Local Dev (SQLite nhanh)

```bash
git clone <REPO_URL> Project-Brain
cd Project-Brain
git checkout develop-ges

python3 -m venv .venv
source .venv/bin/activate
pip install -e .

# Khởi động FastAPI REST, Web Console & HTTP/SSE MCP (mặc định :8080, SQLite local)
python3 -m projectbrain.main serve
```

Mở giao diện quản trị tại `http://localhost:8080/app/docs` (hoặc `/app/admin/gateway`).

### 2. Triển Khai Production Ubuntu ODC Server (`:8090`) & Windows Client Runner

- **Cài đặt mới / Cài đặt lại / Nâng cấp Server GES (`:8090` + PostgreSQL + Mac Mini + Nginx):** xem hướng dẫn đầy đủ copy-paste tại **[deploy/ges/README.md](deploy/ges/README.md)**.
- **Cài đặt máy trạm Windows `pb_runner` (Outbound WS + Chrome Profile riêng + System Tray):** xem **[pb_runner/README-windows.md](pb_runner/README-windows.md)**.

### 3. Kết Nối CodeVista CLI (HTTP Skill Feed + Gateway)

Lưu `~/.config/codevista/codevista.json` trên máy trạm developer (hoặc lấy bản tự sinh tại `/app/onboarding`):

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
  ]
}
```

Đăng nhập và kiểm tra kết nối:

```bash
codevista login --device --gateway-url http://<SERVER_IP>:8090
codevista whoami && codevista auth status --verify
codevista mcp list
```

Cài đặt Client-Kit (commands + `.mcp.json`) cho workspace dự án:

```bash
# macOS / Linux (chỉ định đúng --server-url, --target-dir, --ide codevista)
curl -fsSL "http://<SERVER_IP>:8090/client-kit/install.sh?ide=codevista" | \
  bash -s -- --server-url "http://<SERVER_IP>:8090" \
  --target-dir "." \
  --project-id "<PROJECT_ID>" \
  --token "<YOUR_PB_PAT>" \
  --ide codevista \
  --non-interactive
```

*(Chi tiết lệnh PowerShell cho Windows và lưu ý lọc legacy skills xem tại [deploy/ges/README.md](deploy/ges/README.md#5-cài-đặt-client-codevista-cli--client-kit--windows-pb_runner).)*

---

## Bản Đồ Tài Liệu & Báo Cáo

### Vận Hành & Triển Khai (`GES develop-ges`)
| Tài liệu | Nội dung |
| :--- | :--- |
| **[deploy/ges/README.md](deploy/ges/README.md)** | Hướng dẫn đầy đủ cài đặt mới, cài đặt lại / nâng cấp zero-data-loss, tinh chỉnh 3 tầng Gateway, CodeVista CLI & Client-Kit. |
| **[pb_runner/README-windows.md](pb_runner/README-windows.md)** | Cài đặt, đăng ký `pb_enr_*`, dedicated Chrome profile, System Tray & xử lý sự cố `pb_runner` trên Windows 10/11. |
| **[docs/runbooks/ges-live-graph-and-workflows.md](docs/runbooks/ges-live-graph-and-workflows.md)** | Runbook vận hành Dedicated Server, Nginx SSE/WS, Live Graph Builder, Kill Switch SOP & bảng mã lỗi. |
| **[docs/guides/project-brain-gateway-and-mcp-roi-guide.md](docs/guides/project-brain-gateway-and-mcp-roi-guide.md)** | Hướng dẫn tối ưu hóa token & ROI cho Admin/PM, Dev (CodeVista) và BA/QC (11 nhóm tài liệu). |

### Báo Cáo Kiểm Chứng & Benchmark Thực Tế
| Báo cáo | Nội dung |
| :--- | :--- |
| **[docs/reports/gateway_ab_benchmark_report.md](docs/reports/gateway_ab_benchmark_report.md)** | Báo cáo A/B chi tiết Smart Context (`off` vs `balanced` vs `weak_local`) trên Mac Mini M5 Pro. |
| **[docs/reports/ges-odc-deploy-smoke.md](docs/reports/ges-odc-deploy-smoke.md)** | Biên bản smoke test triển khai GES `:8090` song song `:8080`. |
| **[docs/reports/test_report.json](docs/reports/test_report.json)** | Tổng hợp kết quả kiểm thử tự động trong kho mã nguồn. |

### Tài Liệu Kiến Trúc & Hướng Dẫn Cốt Lõi
| Tài liệu | Nội dung |
| :--- | :--- |
| **[docs/kb/HUONG_DAN_MULTI_SOURCE_VA_AGENT_AUTO_SETUP.md](docs/kb/HUONG_DAN_MULTI_SOURCE_VA_AGENT_AUTO_SETUP.md)** | Multi-Source Project Hub (`project_id@source_id:branch`) & template `AGENTS.md` / `CLAUDE.md`. |
| **[docs/kb/PLUGIN_ARCHITECTURE_GUIDE.md](docs/kb/PLUGIN_ARCHITECTURE_GUIDE.md)** | Kiến trúc Plugin Microkernel, custom plugin & FastMCP extension. |
| **[docs/kb/HUONG_DAN_SU_DUNG_TOAN_DIEN_V3.md](docs/kb/HUONG_DAN_SU_DUNG_TOAN_DIEN_V3.md)** | Sổ tay sử dụng toàn diện v3.0. |
| **[docs/kb/HUONG_DAN_WEB_UI_VA_PHAN_QUYEN_RBAC.md](docs/kb/HUONG_DAN_WEB_UI_VA_PHAN_QUYEN_RBAC.md)** | Hướng dẫn Web UI & phân quyền RBAC. |
| **[docs/kb/HUONG_DAN_MCP_BRANCH_VERSION_VA_PLUGINS.md](docs/kb/HUONG_DAN_MCP_BRANCH_VERSION_VA_PLUGINS.md)** | Thiết lập MCP, branch overlay, document versioning & plugins. |
| **[docs/WORKFLOWS_AND_ARCHITECTURE.md](docs/WORKFLOWS_AND_ARCHITECTURE.md)** | Tham chiếu kiến trúc 4 tầng & luồng nghiệp vụ. |
| **[docs/OCR_LOCAL.md](docs/OCR_LOCAL.md)** | Cấu hình OCR offline (PaddleOCR, RapidOCR ONNX, Local VLM). |
| **[docs/USER_GUIDE_VI.md](docs/USER_GUIDE_VI.md)** | Hướng dẫn sử dụng theo vai trò PM, Tech Lead, BA, QC, Admin. |

---

## Bản Quyền, Giấy Phép & Tuân Thủ Pháp Luật Việt Nam

**Bản quyền © 2025–2026 LÊ QUYẾT CHIẾN — Độc quyền lưu hành / All Rights Reserved.**

Project-Brain / Project-Brain GES là phần mềm độc quyền thuộc quyền sở hữu của **LÊ QUYẾT CHIẾN**, được bảo hộ theo **Luật Sở hữu trí tuệ số 50/2005/QH11** (sửa đổi, bổ sung theo **Luật số 07/2022/QH15**, Điều 14 & Điều 22), đồng thời bảo toàn đầy đủ thông báo ghi nhận nguồn mở bên thứ ba theo **Apache License 2.0** (bao gồm `OpenMemory / Copyright 2025 nullure`). Mọi hoạt động sao chép, dịch ngược, tái phân phối hoặc gỡ bỏ thông báo bản quyền khi chưa có chấp thuận bằng văn bản đều bị nghiêm cấm.

| Tài liệu pháp lý & bảo mật | Nội dung chính |
| :--- | :--- |
| **[LICENSE](LICENSE)** | Giấy phép Bản quyền Độc quyền song ngữ (bản tiếng Việt ưu tiên) & luật điều chỉnh Việt Nam. |
| **[NOTICE](NOTICE)** | Thông báo bản quyền **LÊ QUYẾT CHIẾN** & ghi nhận bắt buộc **OpenMemory** (Apache-2.0 Điều 4(d)). |
| **[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)** | Danh mục đầy đủ giấy phép thư viện Python, extras tùy chọn & tài nguyên offline `static/vendor/`. |
| **[SECURITY.md](SECURITY.md)** | Chính sách an toàn thông tin, SLA phản hồi lỗ hổng & kênh liên hệ cấu hình qua `PB_LEGAL_*`. |
| **[docs/legal/VIETNAM_SECURITY_AND_DATA_COMPLIANCE.md](docs/legal/VIETNAM_SECURITY_AND_DATA_COMPLIANCE.md)** | Ánh xạ tuân thủ Luật ATTT mạng, Luật An ninh mạng, Luật BVDLCN `91/2025/QH15`, Luật CNCNS `71/2025/QH15` & checklist triển khai. |
| **[docs/legal/LIABILITY_AND_CIRCULATION_TERMS.md](docs/legal/LIABILITY_AND_CIRCULATION_TERMS.md)** | Phân định trách nhiệm RACI & hướng dẫn hồ sơ COV, cấp độ ATTT (NĐ 85/2016) và DPIA. |
