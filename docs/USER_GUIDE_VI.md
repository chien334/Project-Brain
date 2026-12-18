# Sổ tay Hướng dẫn Sử dụng Project-Brain v3.2.0 (Từng bước cho Người mới)

> **Dành cho:** PM, Tech Lead, Business Analyst (BA), QC/QA Engineer và Quản trị viên (Admin)  
> **Phiên bản áp dụng:** Project-Brain v3.2.0 (Kiến trúc 2 lớp CodeGraph AST + Silent Background RAG, hỗ trợ Local Ollama MoE & PostgreSQL)

---

## Mục lục

- [Chương 1: Hiểu nhanh Project-Brain trong 2 phút](#chương-1-hiểu-nhanh-project-brain-trong-2-phút)
- [Chương 2: Bắt đầu nhanh trong 5 phút (Từ con số 0)](#chương-2-bắt-đầu-nhanh-trong-5-phút-từ-con-số-0)
- [Chương 3: Hướng dẫn chi tiết theo từng Vai trò (Role-Based Playbooks)](#chương-3-hướng-dẫn-chi-tiết-theo-từng-vai-trò-role-based-playbooks)
  - [3.1 PM / Tech Lead](#31-pm--tech-lead)
  - [3.2 Business Analyst (BA)](#32-business-analyst-ba)
  - [3.3 QC / QA Engineer](#33-qc--qa-engineer)
  - [3.4 Admin / Quản trị hệ thống](#34-admin--quản-trị-hệ-thống)
- [Chương 4: Kịch bản thực chiến mẫu (Tiếp nhận dự án lớn chưa chạy được source code)](#chương-4-kịch-bản-thực-chiến-mẫu)
- [Chương 5: Xử lý sự cố thường gặp (Troubleshooting & FAQ)](#chương-5-xử-lý-sự-cố-thường-gặp-troubleshooting--faq)

---

## Chương 1: Hiểu nhanh Project-Brain trong 2 phút

**Project-Brain v3.2.0** là nền tảng quản trị tri thức kỹ thuật hợp nhất (Source Code + Tài liệu + Yêu cầu + Testcase) giúp đội dự án đọc hiểu, lập kế hoạch, đặc tả và kiểm thử ngay cả khi **dự án cũ chưa thể build hoặc chạy thử source code**.

Điểm cốt lõi của v3.2.0 là **Kiến trúc 2 lớp tách biệt hoàn toàn**:

1. **Lớp 1 — CodeGraph AST (Cấu trúc Source Code thuần túy):**
   - Dùng Tree-sitter phân tích tĩnh (static AST) các file mã nguồn (C#, Java, TypeScript, Python, C/C++, Go, v.v.) **không cần biên dịch hay chạy app**.
   - Lưu danh sách hàm, class, controller, service, quan hệ gọi hàm (`calls`, `imports`, `inherits`) và các cụm module (`Leiden communities`, `God Nodes`).
   - Tuyệt đối **không bị trộn** tiêu đề tài liệu vào đồ thị code khi bật chế độ tách lớp (`PB_DOC_SYNC_GRAPHIFY=false`).
2. **Lớp 2 — Silent Background RAG (Tri thức Tài liệu phân mảnh chạy ngầm):**
   - Nhận các tài liệu rời rạc (PDF, DOCX, XLSX, PPTX, Markdown, ghi chú thiết kế cũ), phân rã theo cấu trúc đề mục (`H1 > H2 > H3`) và lưu vào Document Hub + HSG Vector Memory (PostgreSQL `pgvector` / `pg_trgm`).
   - Khi bạn hỏi đáp hoặc sinh tài liệu/testcase, hệ thống **ngầm truy hồi** ngữ cảnh tài liệu kết hợp với symbol từ CodeGraph để trả lời tự nhiên — **ẩn hoàn toàn** các mảnh vector thô, điểm score hay thuật ngữ kỹ thuật nội bộ khi bật `PB_SILENT_RAG=true`.

```mermaid
flowchart LR
    subgraph Input["1. Nguồn dữ liệu đầu vào"]
        SRC["Source Code Repository<br/>(Chưa cần build/chạy)"]
        DOCS["Tài liệu phân mảnh<br/>(PDF, DOCX, MD, XLSX)"]
    end

    subgraph Layer1["2A. Lớp CodeGraph AST"]
        CLI["CLI: graphify-sync<br/>(Tree-sitter AST + Leiden)"]
        AST[("CodeGraph Store<br/>(Chỉ chứa Code Symbols & Edges)")]
        CLI --> AST
    end

    subgraph Layer2["2B. Lớp Silent Background RAG"]
        HUB["Document Hub<br/>(Versioned Units + ACL)"]
        HSG[("HSG Vector & Trigram Store<br/>(Tách biệt khỏi CodeGraph)")]
        HUB --> HSG
    end

    subgraph Copilot["3. Ứng dụng theo Vai trò (Web UI & API)"]
        PM["PM / Tech Lead<br/>Blind-Spots & Architecture QA"]
        BA["BA<br/>Requirements & RTM Matrix"]
        QC["QC / QA<br/>Testcases + Sanity Warnings"]
    end

    SRC --> CLI
    DOCS -->|"PB_DOC_SYNC_GRAPHIFY=false"| HUB
    AST --> Copilot
    HSG -->|"PB_SILENT_RAG=true (Ẩn chunk thô)"| Copilot
```

---

## Chương 2: Bắt đầu nhanh trong 5 phút (Từ con số 0)

### Bước 1: Mở Web UI & Đăng nhập
1. Mở trình duyệt và truy cập:
   ```text
   http://localhost:8080/dashboard/
   ```
   *(Nếu triển khai trên server nội bộ, thay `localhost:8080` bằng domain/IP do Admin cung cấp).*
2. Nhập tên đăng nhập và mật khẩu được cấp (tài khoản khởi tạo ban đầu thường là `admin` với mật khẩu do Admin cấu hình khi cài đặt).

### Bước 2: Đổi mật khẩu & Xoay Seed Token mặc định (Bắt buộc)
Vì lý do bảo mật, Project-Brain **chặn các thao tác quản trị và phê duyệt** (duyệt tài liệu, tạo baseline, phân quyền) nếu tài khoản vẫn đang dùng *default seed token*.
1. Trên góc phải thanh trên cùng, bấm vào biểu tượng hồ sơ hoặc vào đường dẫn **`/app/settings/profile`** (*My Profile & Keys*).
2. Đổi mật khẩu mới đủ mạnh.
3. Bấm **Rotate Token** (xoay API Token cá nhân — tương ứng endpoint `POST /accounts/{username}/rotate-token`).
4. Lưu lại API Token mới ở nơi an toàn (dùng cho bước chạy CLI `graphify-sync` bên dưới).

> **Lưu ý bảo mật:** Không chia sẻ API Token hoặc dán mật khẩu thật lên chat nhóm công khai.

### Bước 3: Tạo Dự án mới
1. Trên thanh điều hướng trên cùng (Context Bar), bấm nút **`+ New Project`**.
2. Điền các thông tin:
   - **Project ID:** viết liền không dấu, gạch nối (ví dụ: `hospital-emr-legacy`).
   - **Project Name:** tên hiển thị (ví dụ: `Hospital EMR Modernization`).
   - **Description:** mô tả ngắn mục tiêu dự án.
3. Bấm **Create** và chọn dự án vừa tạo ở dropdown **Project** trên thanh trên cùng (nhánh mặc định là `main`).

### Bước 4: Nạp Source Code không cần build/chạy bằng `graphify-sync`
Bạn chỉ cần mã nguồn nằm trên máy (đã `git clone`), **không cần cài SDK của ngôn ngữ đó, không cần compile hay khởi chạy app**.

1. Mở Terminal tại thư mục chứa source code của dự án (và kích hoạt `.venv` của Project-Brain hoặc cài client CLI):
   ```bash
   export PB_URL="http://localhost:8080"
   export PB_API_TOKEN="<YOUR_API_TOKEN>"

   # Cú pháp: projectbrain graphify-sync <project_id> [path] [--branch main] [--url URL]
   .venv/bin/python -m projectbrain.main graphify-sync hospital-emr-legacy . --branch main --url http://localhost:8080
   ```
2. Hệ thống sẽ quét toàn bộ AST đa ngôn ngữ, phân cụm module và đồng bộ lên server.
   - Nếu repo quá lớn và bạn chỉ muốn quét trước thư mục quan trọng: dùng thêm cờ `--scoped src/Controllers,src/Services`.
   - Nếu lần sau chỉ sửa vài file: dùng thêm cờ `--dirty` để chỉ đồng bộ phần thay đổi.

### Bước 5: Nạp & Phân tách dữ liệu tạo RAG (2 hình thức + Tick chọn)
Project-Brain hỗ trợ **nạp đơn lẻ** hoặc **nạp hàng loạt có tick chọn từng file** vào **Document Hub** (`/app/docs`) để bóc tách thành `document_units` và lập chỉ mục ngầm **Silent Background RAG** (không làm nhiễu đồ thị CodeGraph AST):

- **Cách nhanh (1 file):** Vào **`Document Hub`** (`/app/docs`) → bấm **`Tải tài liệu lên`**, chọn/kéo thả 1 file (**PDF, DOCX, XLSX, PPTX, Markdown, JSON, YAML, CSV, TXT, XML hoặc ảnh PNG/JPG/WEBP**), điền `doc_key` → bấm **Upload**.
- **Cách chuẩn cho nhiều tài liệu / thư mục lớn (`Nạp RAG (File / Folder)`):**
  Bấm nút **`Nạp RAG (File / Folder)`** trên thanh công cụ Document Hub (hoặc bấm **`Quét & Tick chọn tài liệu RAG`** ngay tại trang **`Unified KB & Trace`** `/app/kb`) để mở trình nạp **2 hình thức**:
  1. **Hình thức 1 — Upload trực tiếp (Files / `.zip` / Thư mục từ máy cá nhân):**
     - Chọn **Nhiều file / `.zip`** hoặc bấm **`Chọn thư mục từ máy`** (tự động bỏ qua `.git`, `node_modules`, `.venv`, `__pycache__`, `bin`, `obj`…).
     - Xem danh sách tệp trong bảng tick chọn, lọc theo tên, hoặc dùng các nút tick nhanh: **`Tick tất cả hợp lệ`**, **`Docs (.md/.pdf/.docx)`**, **`Data (.json/.yaml/.csv)`**, **`Bỏ chọn hết`**.
  2. **Hình thức 2 — Chỉ định Folder có sẵn (trên máy chủ / Workspace):**
     - Chuyển sang tab **`2. Chỉ định Folder có sẵn`**, nhập đường dẫn thư mục (ví dụ `/home/user/projects/emr-docs` hoặc `.`) hay bấm vào đường dẫn gợi ý nhanh → bấm **`Quét thư mục`**.
     - Bảng kết quả hiển thị rõ từng tệp kèm trạng thái (`Hỗ trợ RAG`, `Không hỗ trợ`, `Quá giới hạn MB`). Tick giữ lại đúng các tệp muốn phân tích (các tệp đã tồn tại cùng mã SHA256 sẽ tự động được bỏ qua không nạp trùng).
  3. **Tùy chọn đích & chạy phân tách RAG:** Chọn `Scope` (`source` / `project_shared`), `Source ID`, `Doc Role`, thư mục đích trong Document Hub và giữ dấu tick **`Giữ nguyên cấu trúc thư mục con`** nếu muốn giữ nguyên cây thư mục → bấm **`Phân tách & Tạo RAG (N)`**.

> **Định dạng hỗ trợ phân tách RAG:** `.md`, `.txt`, `.csv`, `.json`, `.yaml`, `.yml`, `.pdf` (kể cả PDF scan khi bật OCR), `.docx`, `.xlsx`, `.pptx`, `.xml`, `.png`, `.jpg`, `.jpeg`, `.webp` và gói `.zip`.

---

## Chương 3: Hướng dẫn chi tiết theo từng Vai trò (Role-Based Playbooks)

### 3.1 PM / Tech Lead

#### A. Quét "Điểm mù tài liệu" (Blind-Spots), God Nodes & Stack Risks
1. Mở **`Unified KB & Trace`** tại `/app/kb`.
2. Kiểm tra báo cáo **Blind-Spots** (`GET /kb/blind-spots`):
   - **Blind-Spot Modules:** Liệt kê các module có nhiều code symbol trong AST nhưng **chưa được nhắc đến trong tài liệu** (hoặc số lần nhắc dưới ngưỡng tối thiểu), sắp xếp theo độ lớn symbol từ cao xuống thấp.
   - **Documented Modules:** Các module đã có tài liệu phủ sóng kèm tỷ lệ bao phủ (`coverage_ratio`).
   - **God Nodes:** Những class/service trung tâm có số lượng liên kết gọi hàm cao nhất (ví dụ: `PharmacyController`, `BillingService`) — nơi tập trung rủi ro kiến trúc khi thay đổi hoặc nâng cấp.
   - **Stack Risks:** Cảnh báo tĩnh về công nghệ cũ/EOL phát hiện từ cấu hình & AST (ví dụ: `.NET Framework 4.6.1`, Node/CI cấu hình cũ).

#### B. Sinh "Đặc tả nháp" tự động từ CodeGraph AST cho module điểm mù
Khi phát hiện một module quan trọng (ví dụ `Pharmacy`) chưa có tài liệu:
1. Tại bảng **Blind-Spots** trên `/app/kb`, chọn module cần đặc tả và bấm **"Tạo đặc tả nháp"** (gọi `POST /kb/synthesize-module-doc`).
2. Hệ thống thu thập các node AST, luồng gọi hàm đa bước (multi-hop edges) trong module và dùng AI tổng hợp thành bản **Đặc tả Kiến trúc & Luồng nghiệp vụ (Markdown)** ở trạng thái `draft`.
3. Tài liệu nháp được lưu thẳng vào **Document Hub** (`/app/docs`) để BA/Tech Lead rà soát, chỉnh sửa và bấm duyệt (`Approve`) trước khi đưa vào tri thức chính thức.

#### C. Hỏi đáp kiến trúc, Soạn tài liệu dài & Cơ chế Tự nối tiếp trên Workspace Copilot
1. Mở **`Workspace Copilot`** tại `/app/copilot`.
2. Chọn ngữ cảnh (có thể ghim tài liệu cụ thể bằng *Pinned Docs* hoặc chọn *Working Set*).
3. Đặt câu hỏi kiến trúc hoặc chuyển sang tab **Tạo Tài liệu PM/BA** (hệ thống trả lời dạng **Streaming** từng chữ theo thời gian thực để không phải chờ im lặng).
4. **Cơ chế phân chặng & Nối tiếp thông minh (tối ưu cho model local nhỏ):**
   - **Tự động nối tiếp (`Nối tiếp xN`):** Khi sinh nội dung dài chạm ngưỡng token mỗi lượt (`PB_OLLAMA_MAX_TOKENS=900`), hệ thống tự động nhận biết và gọi nối tiếp tối đa 3 chặng (`PB_OLLAMA_MAX_CONTINUATIONS=3`), cắt phần trùng ở mép nối để ghép thành văn bản liền mạch.
   - **Lưu checkpoint bản nháp tự động:** Nếu bạn bấm **`Dừng tạo`** hoặc gặp lỗi/timeout giữa chừng (khi đã tick **`Lưu trực tiếp thành phiên bản mới trong Document Hub`**), phần nội dung đã sinh vẫn được lưu lại ở trạng thái **`draft`**.
   - **Nút `Tiếp tục nối tiếp`:** Khi kết quả hiện nhãn **`Đã dừng`** hoặc **`Còn dang dở`**, bạn chỉ cần bấm **`Tiếp tục nối tiếp`** ngay phía trên văn bản kết quả để AI viết tiếp từ đoạn đang dừng mà không phải soạn lại từ đầu.

---

### 3.2 Business Analyst (BA)

#### A. Quản lý phiên bản tài liệu & So sánh Diff (`/app/docs`)
1. Vào **`Document Hub`** (`/app/docs`).
2. Khi cập nhật tài liệu mới cho cùng `doc_key`, hệ thống lưu phiên bản mới (`v1.0.0` → `v1.1.0`) và giữ nguyên lịch sử.
3. Bấm **Open Diff** trên tài liệu để mở màn hình so sánh **Side-by-Side / Unified Diff** giữa hai phiên bản, thấy rõ từng đoạn yêu cầu được thêm, sửa hoặc xóa.
4. Khi tài liệu đạt chuẩn, người có quyền duyệt (`doc:approve`) tiến hành phê duyệt để chuyển trạng thái sang `approved`/`active`.

#### B. Trích xuất Requirements tự động từ tài liệu cũ/PDF (`/app/ba/workspace`)
1. Vào **`BA Workspace`** (`/app/ba/workspace`).
2. Chọn tài liệu nguồn (`doc_key` và phiên bản) cần bóc tách yêu cầu.
3. Chọn **Chế độ trích xuất (Extraction Mode)**:
   - **`Auto` (Tự động — LLM / Regex):** Ưu tiên phân tích thông minh; tự động fallback về Regex nếu LLM không khả dụng.
   - **`Regex` (Nhanh, không dùng AI):** Bắt theo mẫu mã yêu cầu có cấu trúc sẵn (`REQ-001`, `FR-01`, bảng đặc tả chuẩn) — chạy tức thì.
   - **`LLM` (Chuyên sâu cho tài liệu cũ):** Đọc hiểu văn phong mô tả tự do trong PDF/Word cũ không có mã `REQ-*` chuẩn, tách từng đoạn thành danh sách yêu cầu có tiêu đề, mô tả, độ ưu tiên.
4. Bấm trích xuất và rà soát danh sách Requirements tạo ra. Khi chạy bằng LLM trên tài liệu lớn, hệ thống chia batch theo ngân sách ngữ cảnh và **lưu checkpoint ngay sau mỗi batch hoàn thành** (nếu batch sau gặp lỗi/timeout, các batch trước vẫn đã được lưu an toàn). Khi tài liệu gốc nâng phiên bản, dùng tính năng **Re-anchor** để cập nhật vị trí unit mà **giữ nguyên 100% liên kết** sang Code/Test/UAT cũ.

#### C. Theo dõi Ma trận RTM & Phân tích tác động (`/app/ba/rtm` & `/app/ba/workspace`)
1. Mở **`RTM Matrix`** (`/app/ba/rtm`) để theo dõi độ phủ xuyên suốt: `Requirement ↔ Tài liệu ↔ Code Symbol ↔ API Contract ↔ Testcase ↔ UAT Execution`.
2. Khi có thay đổi phiên bản tài liệu hoặc OpenAPI spec, dùng mục **Analyze Impact** tại `/app/ba/workspace` (chọn `from_version` → `to_version`) để xem ngay:
   - Mức độ rủi ro (`risk_level`) & Breaking Changes của API.
   - Danh sách Requirements bị ảnh hưởng (`impacted_requirements`).
   - Danh sách Code Symbols và Test Intent cần kiểm thử lại.

---

### 3.3 QC / QA Engineer

#### A. Sinh Testcase tự động kết hợp Tài liệu + CodeGraph
Bạn có 2 điểm thao tác chính:
- **Từ Workspace Copilot (`/app/copilot` → Tab `Tạo Testcase cho QC`):**
  - Chọn chế độ **Theo ngữ cảnh/Tài liệu** hoặc **Theo thay đổi phiên bản tài liệu (`from_version` → `to_version`)**.
  - Đánh dấu **`Kèm ngữ cảnh Source Code`** để AI đọc cả luồng code thực tế từ CodeGraph AST.
  - Nhập trọng tâm kiểm thử (ví dụ: *"Tập trung boundary, phân quyền RBAC, timeout thanh toán"*) và số lượng testcase tối đa → bấm **`Sinh Testcase cho QC`**.
- **Từ QC Workbench (`/app/qa/workbench`):**
  - Hỗ trợ import testcase cũ (CSV, XLSX, TestRail XML/JSON), sinh testcase từ Diff, đánh giá Oracle verdict và điều phối **RCA Triage** (`/app/qa/rca`).

#### B. Cách đọc `source_symbols` riêng theo từng Testcase & Cảnh báo `Sanity Warnings`
1. **Đọc `source_symbols` theo từng testcase:**
   - Project-Brain v3.2.0 gắn danh sách `source_symbols` chọn lọc **riêng cho từng testcase** dựa trên nội dung của chính case đó (ví dụ: case về kê đơn thuốc gắn `PharmacyController.AddPrescription`, case về lịch hẹn gắn `AppointmentService.Book`), không lặp chung một danh sách cố định cho mọi case.
   - QC nhìn vào cột tham chiếu / symbol để biết ngay hàm nào trong source code đang thực thi logic của testcase này.
2. **Kiểm tra `Sanity Warnings` (Bộ kiểm định logic sau sinh testcase):**
   - Khi chạy AI local (đặc biệt ở chế độ nhanh `PB_OLLAMA_THINK=false`), model có thể trượt một số chi tiết logic hoặc biên số học. Bộ kiểm định tự động gắn cờ cảnh báo trên từng testcase bị nghi ngờ (không tự ý xóa case) để QC rà soát lại:
     - `EMPTY_STEPS` *(error)*: Testcase chưa có bước thực hiện nào.
     - `NEGATIVE_STEP_CONTRADICTION` *(error)*: Tiêu đề là kịch bản âm tính/lỗi (invalid, unauthorized...) nhưng các bước lại chỉ nhập dữ liệu hợp lệ.
     - `MISSING_EXPECTED_RESULT` *(warning)*: Kết quả mong đợi còn chung chung hoặc bị trống.
     - `CAP_BOUNDARY_CHECK_HINT` *(warning)*: Đề bài có quy định **mức trần/tối đa** (cap/max) kèm tỷ lệ %, nhưng kết quả mong đợi lại tính theo công thức nhân chưa chặn trần.
     - `DUPLICATE_TESTCASE_TITLE` *(warning)*: Trùng tiêu đề với một testcase khác trong cùng đợt sinh.

#### C. Đẩy vào UAT Cycle & Xuất Excel `.xlsx`
1. Tích chọn các testcase đạt yêu cầu (hoặc bấm **`Chọn tất cả`**).
2. Chọn **UAT Cycle** có sẵn trong dropdown hoặc bấm **`Tạo Cycle nhanh`** → đặt tên (ví dụ: `Sprint 18 Regression`) → bấm **`Đẩy vào UAT Cycle`**.
3. Theo dõi tiến độ chạy kiểm thử và sign-off tại **`UAT Cycles`** (`/app/qa/uat`).
4. Để gửi file cho đội ngoài hoặc import công cụ khác, bấm **`Tải Excel (.xlsx)`** hoặc **`Copy Markdown / Gherkin`**.

---

### 3.4 Admin / Quản trị hệ thống

#### A. Phân quyền người dùng & M9 Document ACL (`/app/settings/iam`)
1. Vào **`Identity & RBAC`** (`/app/settings/iam`).
2. Tạo tài khoản thành viên theo vai trò (`admin`, `collaborator`, `reader`) và gán Persona mặc định (`pm`, `ba`, `qc`, `tech_lead`, `developer`, `client`).
   - Lưu ý: Tài khoản `client` (gắn `portal:only`) chỉ truy cập được **`/app/portal`** và bị chặn (HTTP `403`) khỏi toàn bộ API nội bộ (`/pm/*`, `/kb/*`, `/ba/*`, `/qa/*`).
3. Cấu hình **M9 Document ACL** (có thể thao tác qua UI hoặc CLI `projectbrain doc-acl`): giới hạn tài liệu nào (`doc_key`, `folder_prefix`, `doc_role`) được phép (`allow`) hoặc bị chặn (`deny`) đối với từng `username`, `persona`, hoặc `role`. Quy tắc ACL này được áp dụng xuyên suốt cả khi chat Copilot lẫn khi quét Blind-Spots / tổng hợp tài liệu.

#### B. Cấu hình AI Provider (`/app/settings/ai`)
1. Vào **`AI & LLM Settings`** (`/app/settings/ai`).
2. Chọn Provider đang chạy (ví dụ: `ollama` cho server nội bộ bảo mật tuyệt đối, hoặc `openai` / `gemini` nếu được phép dùng cloud).
3. Kiểm tra địa chỉ Ollama (`http://127.0.0.1:11434`), tên model chat (`qwen3.5-35b-a3b-pb`), và bật/tắt **Silent RAG**.
4. Bấm **`Test Connection`** (gọi `POST /pm/ai-settings/test`) trước khi lưu để chắc chắn kết nối thông suốt.

#### C. Phím tắt tăng tốc thao tác
- **`⌘K`** (macOS) hoặc **`Ctrl+K`** (Windows/Linux): Mở **Command Palette** để nhảy nhanh giữa các màn hình (`/app/copilot`, `/app/docs`, `/app/kb`, `/app/ba/workspace`, `/app/qa/workbench`...) hoặc tìm kiếm nhanh.
- **`?`**: Mở bảng **Hướng dẫn & Phím tắt nhanh** ngay trong ứng dụng.

---

## Chương 4: Kịch bản thực chiến mẫu

**Bối cảnh:** Bạn tiếp nhận một hệ thống **Hospital EMR** cũ (~50.000+ symbols trong source code C#/Angular) kèm một thư mục PDF hướng dẫn sử dụng rời rạc, **môi trường build/DB của app EMR hiện chưa dựng được để chạy thử**.

Thực hiện đúng **5 bước** sau:

1. **Bước 1 — Clone repo & Tạo project trên Project-Brain:**
   - Clone source code về máy phân tích (`git clone ...`).
   - Đăng nhập `http://localhost:8080/dashboard/`, đổi mật khẩu, xoay token (`/app/settings/profile`), tạo project `hospital-emr`.
2. **Bước 2 — Quét AST tĩnh không cần build (`graphify-sync`):**
   ```bash
   .venv/bin/python -m projectbrain.main graphify-sync hospital-emr /path/to/hospital-emr --branch main --url http://localhost:8080
   ```
   - Chỉ mất vài phút để dựng bản đồ toàn bộ 50K+ symbols, controller, service, quan hệ gọi hàm mà không cần cài .NET/Visual Studio hay database của EMR.
3. **Bước 3 — Nạp & Tick chọn tài liệu hướng dẫn rời rạc vào lớp ngầm:**
   - Đảm bảo server bật `PB_DOC_SYNC_GRAPHIFY=false` và `PB_SILENT_RAG=true`.
   - Mở **`Document Hub`** (`/app/docs`) → bấm **`Nạp RAG (File / Folder)`** → chọn tab **`2. Chỉ định Folder có sẵn`**, nhập đường dẫn thư mục tài liệu của EMR → bấm **`Quét thư mục`** → tick chọn các file PDF/MD/DOCX cần phân tích (hoặc upload trực tiếp nhiều file/thư mục từ máy) → bấm **`Phân tách & Tạo RAG`**.
   - Toàn bộ tài liệu đi vào Document Hub + Vector Store ngầm theo cấu trúc thư mục con, **0 node rác** lọt vào đồ thị code.
4. **Bước 4 — Quét Điểm mù tài liệu (`/app/kb`):**
   - Kiểm tra kết quả `GET /kb/blind-spots`: bạn biết ngay ví dụ có **15 module đã có tài liệu** và **32 module điểm mù** (như `Pharmacy`, `SSF`, `Accounting`), thấy ngay các **God Nodes** trung tâm (như `PharmacyController`) và cảnh báo **Stack Risks** (ví dụ `.NET Framework 4.6.1`).
5. **Bước 5 — Sinh đặc tả nháp, bóc tách yêu cầu & lập kế hoạch onboarding:**
   - Với các module điểm mù trọng yếu (`Pharmacy`, `Accounting`), bấm **"Tạo đặc tả nháp"** (`POST /kb/synthesize-module-doc`) để sinh ngay đặc tả Markdown từ AST.
   - BA vào `/app/ba/workspace` chạy trích xuất chế độ **`LLM`** trên các PDF cũ để gom thành danh sách Requirements chuẩn hóa đưa vào **RTM Matrix** (`/app/ba/rtm`).
   - PM mở **`Workspace Copilot`** (`/app/copilot`) hỏi lộ trình nâng cấp từng module dựa trên God Nodes và tài liệu vừa tổng hợp; QC mở tab **`Tạo Testcase cho QC`** sinh bộ test hồi quy đầu tiên kèm `source_symbols` để chuẩn bị cho giai đoạn kiểm thử.

---

## Chương 5: Xử lý sự cố thường gặp (Troubleshooting & FAQ)

| Triệu chứng | Nguyên nhân phổ biến | Cách xử lý từng bước |
| :--- | :--- | :--- |
| **Báo lỗi `Ollama Offline` hoặc Test AI thất bại** | Dịch vụ Ollama chưa chạy, bị dừng để giải phóng RAM, hoặc sai URL/port `11434`. | 1. Kiểm tra trên server: `systemctl --user status ollama` và `curl -s http://127.0.0.1:11434/api/tags`.<br>2. Nếu đang tắt, bật lại: `systemctl --user start ollama`.<br>3. Vào `/app/settings/ai` bấm **Test Connection** lại. |
| **AI phản hồi chậm trên CPU (32 GB RAM)** | Model lớn chạy trên CPU thuần đạt ~7–10 tok/s; nếu bật `think=true` hoặc context quá dài sẽ tốn nhiều phút. | 1. Đảm bảo `PB_OLLAMA_THINK=false`, `PB_OLLAMA_MAX_TOKENS=900`, `PB_OLLAMA_MAX_CONTINUATIONS=3`, `PB_RAG_MAX_CONTEXT_CHARS=4000`.<br>2. Sử dụng chế độ **Streaming** trên `/app/copilot` để đọc ngay từng chữ và dùng **`Tiếp tục nối tiếp`** nếu tài liệu dài còn dang dở.<br>3. Thu hẹp phạm vi bằng *Pinned Docs* hoặc *Working Set*. |
| **Lỗi `403 Forbidden` khi duyệt tài liệu hoặc gọi API** | (a) Tài khoản vẫn đang dùng *default seed token*, hoặc (b) tài khoản có role `reader` / `client` (`portal:only`), hoặc (c) bị chặn bởi **M9 Document ACL**. | 1. Vào `/app/settings/profile` bấm **Rotate Token** nếu chưa xoay token mặc định.<br>2. Nhờ Admin kiểm tra role (`collaborator`/`admin`) và quyền `doc:approve` tại `/app/settings/iam`.<br>3. Kiểm tra lại quy tắc M9 Document ACL cho `doc_key` đang thao tác. |
| **Muốn ngắt câu trả lời đang chạy dở trên Copilot** | Prompt hỏi quá rộng khiến Local LLM sinh dài, chiếm slot xử lý duy nhất (`OLLAMA_NUM_PARALLEL=1`). | Bấm nút **`Dừng tạo`** (Stop) ngay cạnh thanh chat trên `/app/copilot`. Backend sẽ phát hiện ngắt kết nối và hủy stream Ollama ngay lập tức để giải phóng slot. |
| **Tìm kiếm không ra symbol source code** | Chưa chạy `graphify-sync` cho đúng `project_id` hoặc chọn nhầm `branch` trên thanh ngữ cảnh trên cùng. | 1. Kiểm tra dropdown **Project** và **Branch** ở header (ví dụ chọn đúng `main` thay vì nhánh rỗng).<br>2. Chạy lại `graphify-sync` cho project đó.<br>3. Nếu vẫn không thấy, kiểm tra kết nối DB và log server. |
