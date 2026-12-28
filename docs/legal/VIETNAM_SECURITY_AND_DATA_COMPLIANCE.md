# Báo Cáo Đáp Ứng Tuân Thủ An Toàn Thông Tin & Bảo Vệ Dữ Liệu Tại Việt Nam

**Sản phẩm:** **Project-Brain / Project-Brain GES**
**Chủ sở hữu:** **LÊ QUYẾT CHIẾN** (`Copyright © 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.`)
**Mục đích tài liệu:** Ánh xạ minh bạch giữa các quy định pháp luật trọng yếu của nước Cộng hòa Xã hội Chủ nghĩa Việt Nam với các **biện pháp kiểm soát kỹ thuật thực tế đã triển khai** trong Project-Brain GES, phục vụ thẩm định an toàn thông tin, vận hành ODC/doanh nghiệp và chuẩn bị hồ sơ pháp lý trước khi đưa vào sử dụng chính thức.

> **Lưu ý minh bạch:** Tài liệu này mô tả mức độ đáp ứng về **kiến trúc kỹ thuật và cấu hình mặc định**. Việc tuân thủ pháp lý đầy đủ tại từng dự án phụ thuộc vào quy chế nội bộ, hạ tầng máy chủ, quy trình nhân sự và hồ sơ đăng ký của **Đơn vị triển khai / Bên Kiểm soát dữ liệu**. Các thủ tục pháp lý chính thức cần được rà soát bởi luật sư/chuyên gia pháp chế có hành nghề tại Việt Nam.

---

## 1. Bảng Ánh Xạ Tuân Thủ Pháp Luật Việt Nam ↔ Kiểm Soát Kỹ Thuật Thực Tế

| Văn bản pháp luật Việt Nam | Yêu cầu trọng tâm liên quan đến phần mềm nội bộ / AI | Biện pháp kỹ thuật đã triển khai trong Project-Brain GES | Cấu hình / Minh chứng đối chiếu | Trách nhiệm còn lại phía Đơn vị triển khai |
| :--- | :--- | :--- | :--- | :--- |
| **Luật An toàn thông tin mạng số 86/2015/QH13** | Bảo đảm tính bảo mật, toàn vẹn, sẵn sàng; phòng chống mã độc và rò rỉ thông tin; kiểm soát truy cập. | Xác thực REST/SSE bắt buộc (`PB_REQUIRE_REST_AUTH=true`), khóa tài khoản khi sai mật khẩu liên tiếp, băm mật khẩu **PBKDF2-HMAC-SHA256 (310.000 vòng)**, băm token SHA-256, quét chặn secret đầu vào (DLP), `airgap-icons.css` + bộ lọc HTML nghiêm ngặt `dompurify.min.js`. | `PB_REQUIRE_REST_AUTH=true`<br>`PB_GATEWAY_BLOCK_SECRETS=true`<br>`PB_AUTH_LOCKOUT_MAX_ATTEMPTS=5`<br>`PB_AUTH_LOCKOUT_SECONDS=300` | Bật HTTPS/TLS nội bộ (Nginx), tường lửa LAN CIDR, quét lỗ hổng định kỳ và xoay vòng mật khẩu/token mặc định ngay khi khởi tạo. |
| **Nghị định số 85/2016/NĐ-CP** | Bảo đảm an toàn hệ thống thông tin theo cấp độ (cấp độ 1–5); phân tách mạng, kiểm soát đặc quyền, sao lưu và giám sát. | Kiến trúc phân tách cổng (`:8090` GES cô lập khỏi `:8080`), cô lập CSDL theo tenant (`pb_ges_proj_*`), **10 Role Presets** gắn **66 MCP catalog tools**, **PM Non-Escalation**, chế độ **Read-Only** toàn cục (`PB_READ_ONLY`), cô lập workspace (`PB_PROJECT_WORKSPACE_ROOT`). | `PB_SERVER_MODE=dedicated_project`<br>`PB_PROJECT_WORKSPACE_ROOT=<abs_path>`<br>`PB_READ_ONLY=false` *(bật khi đóng băng)* | Lập và trình phê duyệt **Hồ sơ đề xuất cấp độ** theo cấp độ thực tế của cơ quan/doanh nghiệp; thiết lập sao lưu ngoại tuyến & diễn tập khôi phục. |
| **Thông tư số 12/2022/TT-BTTTT** | Quy định chi tiết và hướng dẫn NĐ 85/2016/NĐ-CP về kiểm soát truy cập, lưu vết nhật ký kiểm toán, quản lý tài khoản quản trị và an toàn ứng dụng. | Nhật ký kiểm toán `gateway_audit_logs` + chính sách lưu giữ cấu hình được (`PB_AUDIT_RETENTION_DAYS`), tách quyền quản trị viên (`admin`) khỏi `pm`/`auditor`, **không** mở quyền mặc định khi thiếu cấu hình (fail-closed workspace root), mã khôi phục ngoại tuyến dùng một lần. | `PB_GATEWAY_AUDIT_MODE=metadata_only`<br>`PB_AUDIT_RETENTION_DAYS=30`<br>`--no-access-log` trên runtime<br>`projectbrain reset-password` | Đồng bộ nhật ký sang SIEM/syslog nội bộ (nếu yêu cầu lưu dài hạn hơn 30 ngày), thực hiện rà soát tài khoản nghỉ việc định kỳ. |
| **Luật An ninh mạng số 24/2018/QH14** | Phòng chống gián điệp mạng, bảo vệ bí mật nhà nước/doanh nghiệp, an ninh dữ liệu, sẵn sàng phối hợp xử lý sự cố. | **Air-Gap Local ODC (`PB_ODC_LOCAL_ONLY=true`)**: khóa chặn upstream AI công cộng và connector ngoài; giao diện **zero-CDN** (không phát sinh request ra Internet); kết nối `pb_runner` **chỉ outbound** (không mở cổng inbound trên máy trạm); Kill Switch `< 2s`. | `PB_ODC_LOCAL_ONLY=true`<br>CSP chặt (`script-src 'self'`)<br>`PB_WF_KILL_SWITCH_TIMEOUT_MS=2000` | Quản trị tường lửa `pf`/UFW ngăn lưu lượng ngoài LAN; phối hợp cơ quan chức năng khi có sự cố an ninh mạng nghiêm trọng. |
| **Nghị định số 53/2022/NĐ-CP** | Quy định chi tiết Luật An ninh mạng, bao gồm yêu cầu lưu trữ dữ liệu tại Việt Nam đối với các hệ thống thuộc diện áp dụng. | **100% lưu trữ on-premise**: PostgreSQL 16 (hoặc SQLite) đặt hoàn toàn trên máy chủ nội bộ tại Việt Nam; suy luận AI chạy trên máy chủ LAN nội bộ (Mac Mini / GPU Server tại chỗ); không phụ thuộc SaaS lưu trữ đám mây nước ngoài. | `OM_METADATA_BACKEND=postgres`<br>`PB_DB_URL` trỏ máy chủ Việt Nam<br>`PB_ODC_LOCAL_ONLY=true` | Bảo đảm vị trí đặt máy chủ vật lý/IDC tại Việt Nam và chính sách lưu trữ dữ liệu tối thiểu theo thời hạn quy định. |
| **Luật Bảo vệ dữ liệu cá nhân số 91/2025/QH15** *(hiệu lực 01/01/2026)* | Minh bạch trước khi xử lý dữ liệu, nguyên tắc tối thiểu hóa, bảo vệ dữ liệu nhạy cảm, quyền của chủ thể dữ liệu (Điều 4) và phòng chống hành vi bị nghiêm cấm (Điều 7). | Hiển thị thông tin pháp lý & đầu mối liên hệ công khai **trước khi đăng nhập** (`/legal` đọc `legal_metadata.py`); mặc định `metadata_only` không lưu prompt/response thô; `PB_GATEWAY_BLOCK_SECRETS=true`; `PB_ALLOW_REGISTRATION=false` trên production; mã hóa mật khẩu PBKDF2-HMAC-SHA256 & mã hóa tùy chọn session vault (`pbenc:v1:`). | `PB_GATEWAY_AUDIT_MODE=metadata_only`<br>`PB_ALLOW_REGISTRATION=false`<br>`PB_LEGAL_OWNER`, `PB_LEGAL_EMAIL`, `PB_LEGAL_PHONE`, `PB_LEGAL_ADDRESS` | Thông báo quyền riêng tư và thu thập đồng ý hợp lệ của người lao động/người dùng; lập DPIA; đáp ứng yêu cầu thực hiện quyền chủ thể dữ liệu trong thời hạn luật định. |
| **Nghị định số 13/2023/NĐ-CP** | Quy định chi tiết về bảo vệ dữ liệu cá nhân (cơ bản & nhạy cảm), hồ sơ đánh giá tác động (DPIA), thông báo vi phạm dữ liệu và chuyển dữ liệu ra nước ngoài. | Loại bỏ nhu cầu chuyển dữ liệu ra nước ngoài nhờ vận hành air-gap LAN; kiểm soát phạm vi dữ liệu theo từng dự án/tenant DB; hạn chế quyền xuất dữ liệu qua RBAC (`export:download`). | `PB_ODC_LOCAL_ONLY=true`<br>RBAC theo `role_catalog.py`<br>`PB_AUDIT_RETENTION_DAYS=30` | Duy trì hồ sơ xử lý dữ liệu cá nhân, DPIA (nộp cơ quan chuyên trách khi thuộc diện bắt buộc), bổ nhiệm bộ phận/cá nhân bảo vệ dữ liệu cá nhân. |
| **Luật Công nghiệp công nghệ số số 71/2025/QH15** *(hiệu lực 01/01/2026)* | Quản trị rủi ro trí tuệ nhân tạo (AI), minh bạch, khả năng kiểm soát của con người (human oversight) và trách nhiệm khi triển khai công nghệ số. | **Approvals Inbox (Two-Person Gate)** cho bước workflow rủi ro cao; **Kill Switch** ngắt khẩn cấp tác vụ tự động; bảng điều khiển theo dõi sử dụng mô hình & giới hạn hạn mức (`daily cap`, `gateway_audit_logs`); **M8 v2 Living Pitfalls** ghi nhận sai sót AI để cải tiến. | `PB_WF_REQUIRE_TWO_PERSON_APPROVAL=true`<br>`PB_WF_KILL_SWITCH_TIMEOUT_MS=2000`<br>`GET /audit/token-savings` | Thiết lập quy trình con người kiểm duyệt đầu ra AI trước khi đưa vào sản xuất/chẩn đoán/quyết định pháp lý; gắn nhãn và đào tạo nhận thức AI cho nhân sự. |
| **Luật Giao dịch điện tử số 20/2023/QH15** | Bảo đảm tính toàn vẹn, xác thực nguồn gốc và không bị sửa đổi trái phép của thông điệp dữ liệu/tài liệu điện tử. | Kiểm tra **SHA-256** khi đồng bộ tài liệu DMS (chống trùng lặp và phát hiện thay đổi nội dung); tính và trả mã băm **SHA-256** trực tiếp cho cả 6 tài liệu pháp lý qua `get_legal_document()` / `get_legal_info()`; xác thực chữ ký **HMAC-SHA256** tùy chọn cho webhook CI/CD. | `sha256` trong `/legal` API<br>`PB_REQUIRE_WEBHOOK_SIGNATURE=true`<br>`PB_WEBHOOK_SECRET` | Lưu trữ chứng từ ký số/hợp đồng điện tử có chữ ký số hợp pháp trên hệ thống chuyên dụng khi thực hiện giao dịch thương mại. |

---

## 2. Quyền Của Chủ Thể Dữ Liệu (Điều 4 — Luật 91/2025/QH15) & Hành Vi Bị Nghiêm Cấm (Điều 7)

### 2.1. Quyền của chủ thể dữ liệu theo Điều 4 Luật 91/2025/QH15

Project-Brain GES hỗ trợ Đơn vị triển khai (**Bên Kiểm soát dữ liệu**) thực thi các quyền cốt lõi sau:

| Quyền của chủ thể dữ liệu | Cách hệ thống hỗ trợ về mặt kỹ thuật | Lưu ý quy trình vận hành |
| :--- | :--- | :--- |
| **Quyền được biết** | Endpoint & giao diện thông tin pháp lý trước đăng nhập (`/legal`) công bố rõ Chủ sở hữu, mục đích kiểm soát an toàn, chế độ lưu nhật ký (`metadata_only`) và kênh liên hệ (`PB_LEGAL_EMAIL`, `PB_LEGAL_PHONE`). | Đơn vị triển khai ban hành Chính sách bảo vệ dữ liệu nội bộ nêu rõ mục đích, loại dữ liệu và thời gian lưu trữ. |
| **Quyền đồng ý** | Tắt tự đăng ký tự do (`PB_ALLOW_REGISTRATION=false`); tài khoản chỉ được tạo bởi Quản trị viên sau khi nhân sự đã ký cam kết/đồng ý xử lý dữ liệu theo quy chế. | Lưu bằng chứng đồng ý tự nguyện, rõ ràng, có thể kiểm chứng trước khi cấp tài khoản. |
| **Quyền truy cập** | Người dùng xem được hồ sơ tài khoản, phạm vi quyền RBAC và quản trị viên/DPO có thể trích xuất bản ghi liên quan từ CSDL nội bộ (`projectbrain_ges` / tenant DB). | Xác minh danh tính người yêu cầu trước khi bàn giao dữ liệu. |
| **Quyền chỉnh sửa** | Hỗ trợ cập nhật thông tin tài khoản, đổi mật khẩu, đặt lại quyền RBAC hoặc cập nhật/phiên bản hóa tài liệu trong DMS. | Lưu vết quản trị đối với thay đổi quyền hoặc dữ liệu quan trọng. |
| **Quyền xóa** | Cho phép quản trị viên vô hiệu hóa/xóa tài khoản, thu hồi PAT/session, xóa tài liệu dự án và thiết lập thời gian tự động giới hạn nhật ký (`PB_AUDIT_RETENTION_DAYS`). | Đối chiếu nghĩa vụ lưu giữ chứng từ/kiểm toán theo pháp luật chuyên ngành trước khi xóa vĩnh viễn. |
| **Quyền hạn chế xử lý** *(và rút lại đồng ý / phản đối theo quy định)* | Có thể khóa tạm tài khoản, thu hồi quyền truy cập dự án hoặc hạ vai trò/tắt `PB_WF_ENABLE_SESSION_VAULT` ngay lập tức trên `/app/pm/team`. | Thiết lập SLA nội bộ xử lý yêu cầu của chủ thể dữ liệu qua đầu mối `PB_LEGAL_EMAIL`. |

### 2.2. Các hành vi bị nghiêm cấm theo Điều 7 Luật 91/2025/QH15

Đơn vị triển khai và toàn bộ người dùng Project-Brain GES **nghiêm cấm** các hành vi sau:
1. Xử lý dữ liệu cá nhân trái quy định pháp luật hoặc ngoài phạm vi mục đích đã thông báo/được đồng ý;
2. Mua, bán, trao đổi hoặc chuyển giao trái phép dữ liệu cá nhân;
3. Chiếm đoạt, cố ý làm lộ, làm mất hoặc xâm phạm trái phép dữ liệu cá nhân, bao gồm việc **cố tình tắt `PB_ODC_LOCAL_ONLY=true` hoặc `PB_GATEWAY_BLOCK_SECRETS=true`** để đẩy dữ liệu nhạy cảm/cá nhân sang dịch vụ AI công cộng chưa được thẩm định;
4. Sử dụng dữ liệu cá nhân để cản trở, gây thiệt hại hoặc phục vụ hành vi vi phạm an ninh quốc gia, trật tự an toàn xã hội và quyền, lợi ích hợp pháp của tổ chức, cá nhân.

---

## 3. Danh Mục Kiểm Tra Tuân Thủ Trước Khi Triển Khai (Pre-Deployment Checklist — ODC / Doanh Nghiệp Việt Nam)

### Nhóm A — Cô lập mạng, Lưu trữ Việt Nam & Air-Gap
- [ ] Đặt máy chủ ứng dụng Ubuntu, PostgreSQL 16 và máy chủ Local LLM (Mac Mini / GPU nội bộ) tại hạ tầng đặt ở **Việt Nam** trong dải LAN cô lập.
- [ ] Thiết lập **`PB_ODC_LOCAL_ONLY=true`** và xác nhận tường lửa (`ufw` / `pf`) chặn lưu lượng đi ra ngoài tới các API AI công cộng không được phép.
- [ ] Bật proxy **TLS/HTTPS nội bộ** (Nginx) với giới hạn dải IP LAN CIDR và không ghi query string vào access log; chạy uvicorn với `--no-access-log`.
- [ ] Xác minh trên trình duyệt không có request CDN bên ngoài (`fonts.googleapis.com`, `cdnjs.cloudflare.com`, v.v.) và không có lỗi CSP trong Console.

### Nhóm B — Xác thực, Bí mật & Phân quyền (IAM/RBAC)
- [ ] Đặt **`PB_REQUIRE_REST_AUTH=true`**, **`PB_ALLOW_REGISTRATION=false`**, **`PB_DEFAULT_SIGNUP_ROLE=reader`**.
- [ ] Thay mới **`PB_SECRET_KEY`** bằng chuỗi ngẫu nhiên mật mã 64 ký tự hex trở lên và đặt mật khẩu mạnh cho `POSTGRES_PASSWORD`.
- [ ] Đổi mật khẩu mặc định tài khoản `admin` và xoay vòng token khởi tạo mặc định (`pb_tok_admin`) ngay lần đăng nhập đầu tiên.
- [ ] Kiểm tra **`PB_AUTH_LOCKOUT_MAX_ATTEMPTS=5`** và **`PB_AUTH_LOCKOUT_SECONDS=300`** đang có hiệu lực.
- [ ] Rà soát phân quyền đúng vai trò theo **10 Role Presets** (tối thiểu đặc quyền — Least Privilege) và chỉ cấp `export:download`, `graph:build`, `docs:import_server` cho người có nhu cầu.
- [ ] Thiết lập **`PB_WEBHOOK_SECRET`** và **`PB_REQUIRE_WEBHOOK_SIGNATURE=true`** nếu tích hợp CI/CD webhook.

### Nhóm C — DLP, Nhật ký kiểm toán & Workspace Jail
- [ ] Xác nhận **`PB_GATEWAY_BLOCK_SECRETS=true`**.
- [ ] Xác nhận **`PB_GATEWAY_AUDIT_MODE=metadata_only`** (tránh lưu nội dung nhạy cảm vào bảng log).
- [ ] Cấu hình **`PB_AUDIT_RETENTION_DAYS`** (mặc định `30`, điều chỉnh theo quy chế nội bộ/SIEM).
- [ ] Khai báo tường minh đường dẫn tuyệt đối **`PB_PROJECT_WORKSPACE_ROOT`** và kiểm tra quyền đọc tối thiểu của tài khoản service.
- [ ] Cấu hình **`PB_WF_REQUIRE_TWO_PERSON_APPROVAL=true`** nếu bật tính năng Dynamic Workflows rủi ro cao; giữ `PB_WF_ENABLE_SESSION_VAULT=false` trừ khi thực sự cần và đã kiểm soát `PB_SECRET_KEY`.

### Nhóm D — Siêu dữ liệu pháp lý & Hồ sơ quản trị
- [ ] Cấu hình đầy đủ **`PB_LEGAL_OWNER`**, **`PB_LEGAL_EMAIL`**, **`PB_LEGAL_PHONE`**, **`PB_LEGAL_ADDRESS`** trong `.env.ges` / `.env` và kiểm tra phản hồi `/legal` hiển thị cả 6 tài liệu pháp lý với `available: true`.
- [ ] Hoàn tất thông báo bảo vệ dữ liệu cá nhân cho người dùng cuối, lưu bằng chứng đồng ý, và rà soát yêu cầu lập **Hồ sơ đề xuất cấp độ ATTT (NĐ 85/2016/NĐ-CP)** cùng **DPIA (Luật 91/2025/QH15)**.
- [ ] Diễn tập sao lưu/khôi phục PostgreSQL và kiểm thử cơ chế **Kill Switch** trên máy trạm Windows `pb_runner`.
