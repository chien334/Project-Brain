# Chính Sách An Toàn Thông Tin & Tiếp Nhận Báo Cáo Lỗ Hổng Bảo Mật (`SECURITY.md`)

**Chủ sở hữu:** **LÊ QUYẾT CHIẾN**
**Phạm vi áp dụng:** **Project-Brain / Project-Brain GES** (máy chủ FastAPI/MCP, Local ODC AI Gateway `/v1`, cơ sở dữ liệu PostgreSQL/SQLite, Live Graph Builder, DMS, Dynamic Workflows và máy trạm Windows `pb_runner`).
**Phiên bản chính sách:** 1.0 (hiệu lực từ 2026)

---

## 1. Căn Cứ Pháp Lý Tại Việt Nam

Chính sách an toàn thông tin và quy trình ứng phó sự cố của Project-Brain GES được xây dựng nhằm hỗ trợ tuân thủ các văn bản pháp luật trọng yếu của nước Cộng hòa Xã hội Chủ nghĩa Việt Nam:

- **Luật An toàn thông tin mạng số 86/2015/QH13**, **Nghị định số 85/2016/NĐ-CP** (bảo đảm an toàn hệ thống thông tin theo cấp độ) và **Thông tư số 12/2022/TT-BTTTT** (quy định chi tiết, hướng dẫn thi hành Nghị định 85/2016/NĐ-CP);
- **Luật An ninh mạng số 24/2018/QH14** và **Nghị định số 53/2022/NĐ-CP** (lưu trữ dữ liệu, bảo vệ an ninh thông tin và phối hợp xử lý sự cố an ninh mạng);
- **Luật Bảo vệ dữ liệu cá nhân số 91/2025/QH15** (hiệu lực `01/01/2026`) và **Nghị định số 13/2023/NĐ-CP** (bảo vệ dữ liệu cá nhân, phòng chống xâm phạm dữ liệu và nghĩa vụ thông báo vi phạm);
- **Luật Công nghiệp công nghệ số số 71/2025/QH15** (hiệu lực `01/01/2026`) về quản trị rủi ro và minh bạch hệ thống trí tuệ nhân tạo (AI);
- **Luật Giao dịch điện tử số 20/2023/QH15** (bảo đảm tính toàn vẹn dữ liệu bằng mã băm SHA-256).

---

## 2. Kênh Liên Hệ Báo Cáo Bảo Mật (Cấu Hình Động Qua Biến Môi Trường)

Mỗi hệ thống Project-Brain GES triển khai thực tế hiển thị thông tin liên hệ pháp lý & an toàn thông tin của Chủ sở hữu hoặc đầu mối phụ trách được cấu hình qua các biến môi trường sau (từ tệp `.env` / `.env.ges`, hiển thị tại endpoint `/legal` trước và sau đăng nhập):

| Biến môi trường | Vai trò | Giá trị mặc định / Ghi chú |
| :--- | :--- | :--- |
| `PB_LEGAL_OWNER` | Tên Chủ sở hữu / Đơn vị chủ quản | `"LÊ QUYẾT CHIẾN"` |
| `PB_LEGAL_EMAIL` | Email tiếp nhận báo cáo lỗ hổng bảo mật & yêu cầu DLP/DPO | *(Bắt buộc cấu hình trước khi vận hành chính thức)* |
| `PB_LEGAL_PHONE` | Đường dây nóng ứng phó sự cố bảo mật (tùy chọn) | *(Khuyến nghị cấu hình cho hệ thống ODC/doanh nghiệp)* |
| `PB_LEGAL_ADDRESS` | Địa chỉ liên hệ pháp lý tại Việt Nam | `"Việt Nam"` |

> **Lưu ý:** Vui lòng **không** mở Issue công khai hoặc chia sẻ chi tiết lỗ hổng bảo mật, khóa bí mật (`PB_SECRET_KEY`, PAT token), hay dữ liệu cá nhân thật trên các kênh công cộng trước khi lỗ hổng được xác nhận và khắc phục.

---

## 3. Quy Trình & Thời Hạn Phản Hồi (SLA)

Khi báo cáo được gửi tới kênh bảo mật hợp lệ kèm mô tả tái hiện tối thiểu (bước tái hiện, phiên bản, ảnh hưởng ước tính, **không** kèm dữ liệu sản xuất thật), chúng tôi áp dụng cam kết thời gian xử lý mục tiêu như sau:

| Mức độ nghiêm trọng | Mô tả điển hình | Xác nhận tiếp nhận | Mục tiêu chẩn đoán & bản vá / khuyến nghị giảm thiểu |
| :--- | :--- | :---: | :---: |
| **Critical (Nghiêm trọng)** | RCE, vượt xác thực/IAM/RBAC, leo thang đặc quyền sang `admin`, thoát workspace jail, rò rỉ khóa bí mật/dữ liệu diện rộng trên bản air-gap | **`<= 24 giờ`** | Ưu tiên khẩn cấp; cung cấp biện pháp cô lập/khắc phục tạm thời ngay sau xác minh và bản vá sớm nhất có thể |
| **High (Cao)** | Vượt kiểm soát DLP nghiêm trọng, giả mạo webhook/session, XSS lưu trữ, lỗi `pb_runner` bỏ qua Kill Switch hoặc rò rỉ dữ liệu liên dự án | **`<= 72 giờ`** | Lập kế hoạch vá khẩn cấp và kiểm thử hồi quy an toàn |
| **Medium (Trung bình)** | Lỗi cấu hình hardening, giới hạn tốc độ (rate-limit), thiếu cảnh báo audit, lỗi tiết lộ siêu dữ liệu không nhạy cảm | **`<= 7 ngày`** | Đưa vào chu kỳ phát hành bảo trì kế tiếp |
| **Low (Thấp)** | Đề xuất cải tiến bảo mật chiều sâu, tài liệu hoặc hardening tùy chọn | Ghi nhận định kỳ | Xem xét theo lộ trình sản phẩm |

*Ghi chú: Đối với hệ thống đã đưa vào vận hành tại Đơn vị triển khai có dữ liệu cá nhân bị ảnh hưởng, Bên Kiểm soát dữ liệu chịu trách nhiệm thông báo cơ quan chuyên trách bảo vệ dữ liệu cá nhân theo đúng thời hạn luật định của Luật Bảo vệ dữ liệu cá nhân số 91/2025/QH15 và Nghị định 13/2023/NĐ-CP.*

---

## 4. Các Biện Pháp Kiểm Soát Bảo Mật Đã Triển Khai Trong Kiến Trúc

1. **Vận hành Air-Gap & Cô lập mạng (`PB_ODC_LOCAL_ONLY=true`):**
   - Khóa chặn upstream AI công cộng và các connector bên ngoài; chỉ định tuyến LLM tới máy chủ nội bộ qua mạng LAN được kiểm soát tường lửa.
   - Giao diện Web Console (`/app/*`) **zero-CDN**: toàn bộ icon SVG (`airgap-icons.css`), bộ lọc HTML (`dompurify.min.js`) và `vis-network.min.js` phục vụ nội bộ từ `/static/vendor/`, đáp ứng CSP chặt (`script-src 'self'`, `font-src 'self' data:`, `img-src 'self' data: blob:`).
2. **DLP & Ngăn chặn rò rỉ bí mật (`PB_GATEWAY_BLOCK_SECRETS=true`):**
   - Tự động quét và chặn token/secret/khóa API trong prompt đầu vào tại Local ODC AI Gateway trước khi chuyển tới máy chủ LLM.
   - Khuyến nghị triển khai sau Nginx TLS nội bộ với cấu hình không ghi query string và chạy server với `--no-access-log`.
3. **Nhật ký kiểm toán tối thiểu hóa dữ liệu (`PB_GATEWAY_AUDIT_MODE=metadata_only`):**
   - Mặc định không lưu nội dung thô prompt/response; chỉ lưu siêu dữ liệu kỹ thuật và thống kê tiết kiệm token.
   - Vòng đời lưu trữ kiểm soát qua `PB_AUDIT_RETENTION_DAYS` (mặc định `30` ngày, giới hạn hợp lệ `1–3650`).
4. **Workspace Jail đóng an toàn (Fail-Closed `PB_PROJECT_WORKSPACE_ROOT`):**
   - Nếu `PB_PROJECT_WORKSPACE_ROOT` rỗng, không tồn tại hoặc không có quyền đọc, server trả `503 workspace_root_unconfigured` và **không** tự rơi về `cwd`.
   - Bộ đọc tài liệu pháp lý (`legal_metadata.py`) sử dụng allowlist cứng, `O_NOFOLLOW` chống symlink, chặn path traversal và giới hạn kích thước tệp `2 MiB`.
5. **Xác thực & Kiểm soát truy cập phân tầng (IAM/RBAC):**
   - Mật khẩu băm bằng **PBKDF2-HMAC-SHA256 (310.000 vòng lặp)** với salt ngẫu nhiên và so sánh thời gian hằng (`hmac.compare_digest`); token/session lưu dưới dạng băm SHA-256.
   - Hỗ trợ **10 Role Presets** gắn với **66 MCP catalog tools**, nguyên tắc **PM Non-Escalation**, khóa tài khoản tạm thời chống dò mật khẩu (`PB_AUTH_LOCKOUT_MAX_ATTEMPTS`, `PB_AUTH_LOCKOUT_SECONDS`), và mã khôi phục dùng một lần (`projectbrain reset-password --generate-recovery-code`).
6. **Kiểm soát tác nhân máy trạm (`pb_runner`) & Kill Switch:**
   - Kết nối chỉ **outbound** (không mở cổng inbound trên máy trạm Windows), cô lập Chrome profile riêng, hỗ trợ phê duyệt 2 người (`PB_WF_REQUIRE_TWO_PERSON_APPROVAL`) và Kill Switch (`PB_WF_KILL_SWITCH_TIMEOUT_MS=2000`).

---

## 5. Nghiêm Cấm Khai Thác Trái Phép (Rules of Engagement)

Nghiêm cấm mọi tổ chức, cá nhân thực hiện các hành vi sau khi chưa có **ủy quyền bằng văn bản** của Chủ sở hữu và/hoặc Đơn vị triển khai:

- Kiểm thử xâm nhập (pentest), quét lỗ hổng tự động gây quá tải hoặc tấn công từ chối dịch vụ (DoS/DDoS) vào hệ thống đang vận hành;
- Khai thác lỗ hổng để truy cập, sao chép, sửa đổi hoặc hủy hoại dữ liệu thật, dữ liệu cá nhân hoặc bí mật kinh doanh;
- Cài cắm mã độc, persistence, backdoor, hoặc sử dụng thông tin thu thập được để tống tiền/công bố trái phép.

Mọi hành vi xâm phạm trái phép sẽ bị xử lý theo **Bộ luật Hình sự**, **Luật An ninh mạng số 24/2018/QH14**, **Luật An toàn thông tin mạng số 86/2015/QH13** và các quy định pháp luật liên quan của Việt Nam.

---

## 6. Nguyên Tắc Công Bố Có Trách Nhiệm (Coordinated Disclosure)

Chủ sở hữu hoan nghênh các nhà nghiên cứu bảo mật và quản trị viên báo cáo lỗ hổng thiện chí. Đối với các báo cáo hợp lệ, tuân thủ Mục 5 và không làm ảnh hưởng dữ liệu người dùng, chúng tôi cam kết phối hợp xác minh minh bạch, giữ bí mật danh tính người báo cáo (nếu được yêu cầu) và ghi nhận đóng góp sau khi bản vá được phát hành an toàn.
