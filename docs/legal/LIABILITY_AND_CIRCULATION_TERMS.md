# Điều Khoản Lưu Hành, Phân Định Trách Nhiệm & Hướng Dẫn Pháp Lý Tại Việt Nam

**Sản phẩm:** **Project-Brain / Project-Brain GES**
**Chủ sở hữu:** **LÊ QUYẾT CHIẾN** (`Copyright © 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.`)
**Liên quan:** [`LICENSE`](../../LICENSE) · [`NOTICE`](../../NOTICE) · [`THIRD_PARTY_NOTICES.md`](../../THIRD_PARTY_NOTICES.md) · [`SECURITY.md`](../../SECURITY.md) · [`VIETNAM_SECURITY_AND_DATA_COMPLIANCE.md`](VIETNAM_SECURITY_AND_DATA_COMPLIANCE.md)

> **Lưu ý tư vấn quan trọng (Advisory Note):** Tài liệu này được biên soạn nhằm hỗ trợ **mức độ sẵn sàng kỹ thuật và chuẩn bị hồ sơ pháp lý nội bộ** trước khi lưu hành Project-Brain GES tại Việt Nam. Nội dung **không thay thế ý kiến tư vấn pháp lý chính thức** của luật sư. Trước khi ký hợp đồng thương mại quy mô lớn, nộp hồ sơ đăng ký tại **Cục Bản quyền tác giả (COV)**, nộp **Hồ sơ đề xuất cấp độ ATTT**, hoặc nộp **DPIA**, Chủ sở hữu và Đơn vị triển khai nên nhờ luật sư/đơn vị tư vấn pháp lý có hành nghề tại Việt Nam rà soát lại biểu mẫu và hiệu lực văn bản hướng dẫn mới nhất.

---

## 1. Điều Kiện Lưu Hành Hợp Pháp

Để lưu hành, bàn giao hoặc triển khai **Project-Brain / Project-Brain GES** hợp pháp tại Việt Nam:

1. **Quyền tác giả rõ ràng:** Mọi bản phát hành giữ nguyên thông báo bản quyền của **LÊ QUYẾT CHIẾN** tại `LICENSE`, `NOTICE`, `pyproject.toml`, mô-đun khóa cứng `src/projectbrain/core/ownership_seal.py` (niêm phong bằng chữ ký số Ed25519, không thể ghi đè qua `.env`) và thông tin pháp lý trên giao diện `/legal`.
2. **Sạch giấy phép nguồn mở (Clean OSS Hygiene):** Giữ nguyên `NOTICE` (thông báo gốc **Apache License 2.0 Điều 4(d)** cho `OpenMemory / Copyright 2025 nullure`) và `THIRD_PARTY_NOTICES.md` (đặc biệt lưu ý phạm vi `LGPL` đối với `psycopg2-binary`, `PyGithub` và cảnh báo `AGPL-3.0`/thương mại đối với extra tùy chọn `pymupdf`).
3. **Văn bản cấp phép:** Có hợp đồng cấp phép sử dụng nội bộ/thương mại hoặc biên bản giao nhận quyền sử dụng bằng văn bản do **LÊ QUYẾT CHIẾN** ký kết.
4. **Cấu hình an toàn tối thiểu:** Hoàn thành checklist tiền triển khai trong [`VIETNAM_SECURITY_AND_DATA_COMPLIANCE.md`](VIETNAM_SECURITY_AND_DATA_COMPLIANCE.md) (bật `PB_ODC_LOCAL_ONLY=true`, `PB_REQUIRE_REST_AUTH=true`, `PB_GATEWAY_BLOCK_SECRETS=true`, thay `PB_SECRET_KEY`, đổi mật khẩu mặc định và cấu hình `PB_LEGAL_EMAIL`).

---

## 2. Phân Định Trách Nhiệm Pháp Lý (Ma Trận RACI)

Quy ước: **R** (*Responsible* — Thực hiện chính) · **A** (*Accountable* — Chịu trách nhiệm cuối cùng) · **C** (*Consulted* — Tư vấn/Phối hợp) · **I** (*Informed* — Được thông báo).

| Hạng mục trách nhiệm | Chủ sở hữu phần mềm (`LÊ QUYẾT CHIẾN`) | Đơn vị triển khai / Khách hàng (`Deployer` / `Bên Kiểm soát dữ liệu`) |
| :--- | :---: | :---: |
| Quyền sở hữu trí tuệ mã nguồn độc quyền & đăng ký COV | **A / R** | **I** |
| Duy trì thông báo nguồn mở (`NOTICE`, `THIRD_PARTY_NOTICES.md`) cho gói lõi | **A / R** | **I** |
| Thiết kế an toàn mặc định (không mã độc/backdoor, DLP, air-gap, RBAC, PBKDF2) | **A / R** | **I** |
| Tiếp nhận báo cáo lỗ hổng & phát hành bản vá theo SLA tại `SECURITY.md` | **A / R** | **C / I** |
| Mua/lựa chọn extra tùy chọn (đặc biệt kiểm tra `pymupdf` AGPL) & trọng số mô hình AI cục bộ | **C** | **A / R** |
| Hạ tầng máy chủ tại Việt Nam, TLS/HTTPS, tường lửa LAN, sao lưu & phục hồi sự cố | **I** | **A / R** |
| Quản lý tài khoản, đổi mật khẩu/token mặc định, phân quyền RBAC & thu hồi quyền nhân sự nghỉ việc | **I** | **A / R** |
| Quản lý khóa bí mật (`PB_SECRET_KEY`, mật khẩu PostgreSQL, `PB_WEBHOOK_SECRET`) | **I** | **A / R** |
| Hợp pháp hóa dữ liệu đầu vào, thu thập sự đồng ý & bảo vệ quyền chủ thể dữ liệu (Luật 91/2025/QH15) | **I** | **A / R** |
| Lập & nộp hồ sơ DPIA / thông báo vi phạm dữ liệu cá nhân cho cơ quan chuyên trách | **C** *(cung cấp tài liệu kỹ thuật)* | **A / R** |
| Lập & trình phê duyệt Hồ sơ đề xuất cấp độ ATTT (NĐ 85/2016/NĐ-CP & TT 12/2022/TT-BTTTT) | **C** *(cung cấp tài liệu kiến trúc)* | **A / R** |
| Rà soát của con người đối với kết quả đầu ra AI trước khi ra quyết định nghiệp vụ (Luật 71/2025/QH15) | **I** | **A / R** |

---

## 3. Hướng Dẫn Hồ Sơ Đăng Ký Quyền Tác Giả Chương Trình Máy Tính Tại Việt Nam (COV)

Theo **Luật Sở hữu trí tuệ số 50/2005/QH11 (sửa đổi, bổ sung theo Luật số 07/2022/QH15)**, quyền tác giả phát sinh tự động khi tác phẩm được sáng tạo và thể hiện dưới hình thức vật chất nhất định. Tuy nhiên, để tạo **chứng cứ pháp lý mạnh nhất** khi lưu hành thương mại, đấu thầu hoặc giải quyết tranh chấp, Chủ sở hữu (**LÊ QUYẾT CHIẾN**) nên thực hiện đăng ký cấp **Giấy chứng nhận đăng ký quyền tác giả chương trình máy tính** tại **Cục Bản quyền tác giả (COV) — Bộ Văn hóa, Thể thao và Du lịch**.

### Danh mục hồ sơ chuẩn bị tham khảo

1. **Tờ khai đăng ký quyền tác giả** (theo mẫu hiện hành của Bộ VHTTDL, do **LÊ QUYẾT CHIẾN** ký tên);
2. **Hai (02) bản sao tác phẩm chương trình máy tính**, bao gồm:
   - Bản in mã nguồn phần lõi độc quyền (hoặc 25 trang đầu + 25 trang cuối mã nguồn đại diện theo quy định thực tiễn hiện hành của COV) kèm **giao diện người dùng/kiến trúc**;
   - Tệp lưu trữ điện tử (CD/USB hoặc hình thức số hóa theo hướng dẫn của COV) chứa mã nguồn, kèm tài liệu mô tả tính năng & kiến trúc tổng quan;
3. **Bản cam đoan của tác giả/chủ sở hữu** rằng Phần mềm là do mình tự sáng tạo (chỉ rõ phần kế thừa hợp pháp **OpenMemory — Apache License 2.0** và các thư viện nguồn mở phụ thuộc, không sao chép trái phép từ tác phẩm khác);
4. **Giấy tờ định danh của chủ sở hữu** (bản sao CCCD của **LÊ QUYẾT CHIẾN**; nếu chuyển giao cho pháp nhân hoặc đăng ký thông qua tổ chức đại diện thì bổ sung hợp đồng giao việc/chuyển nhượng/giấy ủy quyền theo đúng quy định);
5. **Biên lai/chứng từ nộp lệ phí** theo quy định của Bộ Tài chính tại thời điểm nộp hồ sơ;
6. **Ghi chú kỹ thuật hữu ích:** Lưu giữ mã băm **SHA-256** của bản phát hành/snapshot mã nguồn và git commit/tag tương ứng để đối chiếu tính toàn vẹn (tham chiếu **Luật Giao dịch điện tử 20/2023/QH15**).

---

## 4. Hồ Sơ Đề Xuất Cấp Độ An Toàn Hệ Thống Thông Tin (NĐ 85/2016/NĐ-CP & TT 12/2022/TT-BTTTT)

Khi triển khai Project-Brain GES tại cơ quan nhà nước, tổ chức tài chính hoặc doanh nghiệp có hệ thống thuộc diện phải phê duyệt cấp độ an toàn thông tin, **Đơn vị triển khai (Chủ quản hệ thống)** chịu trách nhiệm lập và trình thẩm định hồ sơ:

1. **Thuyết minh đề xuất cấp độ an toàn hệ thống thông tin** (mô tả mục đích, phạm vi dữ liệu, sơ đồ logic & vật lý cô lập LAN `:8090`, kết nối Mac Mini / PostgreSQL 16 / Windows `pb_runner`);
2. **Báo cáo đánh giá hiện trạng & phương án bảo đảm an toàn thông tin** theo đúng cấp độ đề xuất (tham khảo tiêu chuẩn TCVN 11930:2017 và Thông tư 12/2022/TT-BTTTT):
   - Phương án quản lý (chính sách mật khẩu, phân quyền 10 role presets, đào tạo nhận thức AI/ATTT, quy trình ứng phó sự cố);
   - Phương án kỹ thuật (tường lửa, TLS/HTTPS nội bộ, `PB_ODC_LOCAL_ONLY=true`, `PB_GATEWAY_BLOCK_SECRETS=true`, `PB_GATEWAY_AUDIT_MODE=metadata_only`, `PB_PROJECT_WORKSPACE_ROOT`, sao lưu định kỳ);
3. **Tài liệu đính kèm từ Project-Brain GES:** `SECURITY.md`, [`VIETNAM_SECURITY_AND_DATA_COMPLIANCE.md`](VIETNAM_SECURITY_AND_DATA_COMPLIANCE.md), `deploy/ges/README.md`, `docs/runbooks/ges-live-graph-and-workflows.md`.

---

## 5. Hồ Sơ Đánh Giá Tác Động Xử Lý Dữ Liệu Cá Nhân (DPIA — Luật 91/2025/QH15)

Trách nhiệm lập, lưu giữ và gửi hồ sơ DPIA thuộc về **Bên Kiểm soát dữ liệu** (hoặc **Bên Kiểm soát và Xử lý dữ liệu cá nhân**) tại **Đơn vị triển khai**:

1. **Kiểm kê dữ liệu xử lý trong Project-Brain GES:**
   - Thông tin tài khoản người dùng nội bộ (tên đăng nhập, vai trò RBAC, mật khẩu đã băm PBKDF2-HMAC-SHA256, mã băm token/session);
   - Nhật ký kiểm toán truy cập & sử dụng LLM (`metadata_only` mặc định, thời hạn lưu `PB_AUDIT_RETENTION_DAYS`);
   - Dữ liệu dự án/tài liệu SDLC do Đơn vị triển khai chủ động nạp vào DMS (cần kiểm soát trước để tránh nạp dữ liệu nhạy cảm không cần thiết).
2. **Xác nhận luồng dữ liệu khép kín:** Ghi rõ hệ thống chạy **on-premise tại Việt Nam**, `PB_ODC_LOCAL_ONLY=true`, **không** tự động chuyển dữ liệu cá nhân ra nước ngoài hay sang nền tảng AI đám mây công cộng.
3. **Biện pháp bảo vệ & đánh giá rủi ro tồn dư:** Tham chiếu các kiểm soát DLP, RBAC, workspace jail, encryption-at-rest của ổ đĩa/CSDL (do Đơn vị triển khai kích hoạt ở tầng hạ tầng) và cơ chế ứng phó sự cố theo `SECURITY.md`.
4. **Hồ sơ cập nhật định kỳ:** Cập nhật DPIA khi thay đổi mô hình AI upstream, mở rộng connector bên ngoài, thay đổi `PB_GATEWAY_AUDIT_MODE`, hoặc thay đổi cơ cấu dữ liệu cá nhân được xử lý.

---

## 6. Nguyên Tắc Soạn Thảo Hợp Đồng Thương Mại Khuyến Nghị

Khi ký kết hợp đồng triển khai Project-Brain GES với khách hàng/đối tác tại Việt Nam, nên quy định rõ tối thiểu các phụ lục sau:
- **Phạm vi cấp phép:** Tên dự án, số lượng máy chủ/instance, thời hạn, quyền sử dụng nội bộ hay triển khai cho khách hàng ODC, điều khoản nghiêm cấm tái phân phối/dịch ngược;
- **Phụ lục An toàn thông tin & DPA:** Phân định Bên Kiểm soát dữ liệu (Khách hàng) và phạm vi hỗ trợ kỹ thuật của Chủ sở hữu, SLA xử lý lỗ hổng bảo mật (`SECURITY.md`), quy định không nạp dữ liệu mật khi chưa mã hóa hạ tầng;
- **Phụ lục Nguồn mở (OSS Disclosure):** Đính kèm `NOTICE` và `THIRD_PARTY_NOTICES.md` (ghi rõ trạng thái `pymupdf` nếu có hoặc không kích hoạt extra `ocr`);
- **Luật điều chỉnh & giải quyết tranh chấp:** Pháp luật nước Cộng hòa Xã hội Chủ nghĩa Việt Nam; chọn rõ Tòa án nhân dân có thẩm quyền tại Việt Nam hoặc Trung tâm Trọng tài Quốc tế Việt Nam (VIAC).

---

## Niêm Phong Mã Nguồn Bằng Chữ Ký Số Ed25519 & Chống Sao Chép Trái Phép

Để ngăn chặn việc sửa đổi thông tin bản quyền, giả mạo chủ sở hữu hoặc chỉnh sửa trái phép mã nguồn khi bàn giao và vận hành, **Project-Brain / Project-Brain GES** áp dụng cơ chế khóa cứng quyền sở hữu kết hợp niêm phong mật mã **Ed25519**:

### 1. Khóa Cứng Quyền Sở Hữu Trong Mã Nguồn (Chống Ghi Đè Qua `.env`)
- Thông tin chủ sở hữu (**LÊ QUYẾT CHIẾN**), năm bản quyền, tên giấy phép độc quyền và thẩm quyền tài phán tại Cộng hòa Xã hội Chủ nghĩa Việt Nam được **khóa cứng trực tiếp trong mã nguồn** tại `src/projectbrain/core/ownership_seal.py` (không đọc từ biến môi trường).
- Mọi hành vi thiết lập `PB_LEGAL_OWNER` (hoặc các biến cũ `PB_LEGAL_COPYRIGHT_YEAR`, `PB_LEGAL_LICENSE_NAME`, `PB_LEGAL_JURISDICTION`) trong tệp `.env` sẽ **bị bỏ qua hoàn toàn** và được ghi nhận vào nhật ký hệ thống như một **cảnh báo hành vi cố ý can thiệp/giả mạo (tamper attempt)**.
- Tệp `.env` chỉ còn phục vụ thông tin liên hệ vận hành tại điểm triển khai (`PB_LEGAL_EMAIL`, `PB_LEGAL_PHONE`, `PB_LEGAL_ADDRESS`) và cờ cưỡng chế kiểm tra niêm phong (`PB_SEAL_ENFORCE_STRICT`).

### 2. Quản Lý Khóa Bí Mật Ed25519 Ngoại Tuyến & Phạm Vi Niêm Phong
- Chủ sở hữu (**LÊ QUYẾT CHIẾN**) nắm giữ khóa bí mật Ed25519 ngoại tuyến tại máy phát hành được bảo vệ riêng:
  - Đường dẫn khuyến nghị: `~/.projectbrain-keys/le_quyet_chien_ed25519.pem`
  - Phân quyền bắt buộc: `chmod 600 ~/.projectbrain-keys/le_quyet_chien_ed25519.pem`
  - **Tuyệt đối không commit lên Git**, không đưa vào Docker image và không sao chép lên máy chủ khách hàng (đã bổ sung quy tắc chặn cứng tại `.gitignore`: `*.ed25519.pem`, `*.signing.key`, `.projectbrain-keys/`, `le_quyet_chien_*.pem`).
- Khóa bí mật này ký số tệp bảng kê nguồn gốc `_provenance_manifest.json`, ghi nhận mã băm mật mã của toàn bộ **tệp mã nguồn Python**, **tài liệu pháp lý** (`LICENSE`, `NOTICE`, `docs/legal/*`) và **giao diện lõi (core UI)**. Khóa công khai tương ứng được nhúng cố định trong `src/projectbrain/core/ownership_seal.py` để xác minh độc lập.

### 3. Xác Minh Tính Toàn Vẹn Ngoại Tuyến & Chế Độ Khởi Động Fail-Closed
- **Xác minh bằng CLI (ngoại tuyến, không cần kết nối mạng):**
  ```bash
  projectbrain verify-seal
  ```
- **Xác minh trực tiếp qua HTTP API trên hệ thống đang chạy:**
  ```text
  GET /legal/seal
  ```
- **Chế độ từ chối khởi động khi bị chỉnh sửa (Fail-Closed):** Thiết lập `PB_SEAL_ENFORCE_STRICT=true` trong `.env` tại môi trường production để máy chủ **tự động từ chối khởi động** nếu phát hiện chữ ký Ed25519 không hợp lệ hoặc bất kỳ tệp mã nguồn, giấy phép hay giao diện lõi nào bị chỉnh sửa ngoài bản phát hành chính thức.

### 4. Quy Trình Ký Lại Sau Mỗi Bản Phát Hành Hợp Lệ
Sau khi **LÊ QUYẾT CHIẾN** hoàn tất cập nhật mã nguồn cho một bản phát hành được ủy quyền, thực hiện đóng dấu tiêu đề nguồn gốc và ký lại manifest bằng khóa bí mật ngoại tuyến:
```bash
python scripts/stamp_and_sign_source.py --stamp-headers --sign ~/.projectbrain-keys/le_quyet_chien_ed25519.pem
```
Chỉ commit các tệp mã nguồn đã đóng dấu và tệp `_provenance_manifest.json` đã ký; kiểm tra `git status` để chắc chắn không có tệp khóa `.pem` nào bị đưa vào kho lưu trữ.

### 5. Lưu Ý Kỹ Thuật Trung Thực (Phạm Vi Bảo Vệ & Khuyến Nghị Phân Phối Thương Mại)
- Chữ ký số **Ed25519** kết hợp với tiêu đề nguồn gốc nhúng trong từng tệp mã nguồn cung cấp **cơ chế phát hiện chỉnh sửa bằng mật mã (cryptographic tamper detection)** và tạo **chứng cứ pháp lý kỹ thuật số (forensic evidence) có giá trị cao** phục vụ đăng ký tại **Cục Bản quyền tác giả (COV)** cũng như giải quyết tranh chấp xâm phạm quyền tác giả theo Luật Sở hữu trí tuệ và Luật Giao dịch điện tử.
- Tuy nhiên, chữ ký số không mã hóa hay ẩn nội dung văn bản của tệp `.py` nếu bàn giao trực tiếp mã nguồn mở đọc. Đối với các gói bàn giao thương mại cho khách hàng bên ngoài có yêu cầu **ngăn đọc trực tiếp mã nguồn `.py`**, khuyến nghị kết hợp niêm phong Ed25519 với hình thức **phân phối nhị phân đã biên dịch (compiled binary distribution)** bằng **Cython (`.so` / `.pyd`)** hoặc **Nuitka**.

