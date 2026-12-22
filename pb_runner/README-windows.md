# Project-Brain Windows 10/11 Client Runner (`pb_runner`) Setup Guide
**Hướng dẫn cài đặt & vận hành `pb_runner` trên Windows 10/11 (Song ngữ VI / EN)**

> **An toàn máy trạm nhân viên / Workstation Safety Guarantees**
> - **Zero Inbound Ports / Không mở cổng mạng vào**: `pb_runner` chỉ mở kết nối outbound tới máy chủ Project-Brain LAN (WebSocket `ws://` / `wss://`, tự động dự phòng HTTP Long-Poll).
> - **Dedicated Chrome Profile / Profile Chrome tách biệt hoàn toàn**: Dùng `%LOCALAPPDATA%\PB-Chrome-Profile` riêng cho tự động hóa Web AE — **KHÔNG bao giờ đụng hay tắt (kill) trình duyệt Chrome cá nhân của nhân viên**.
> - **Scoped URL Guard (`INV-WF-08`)**: Mọi điều hướng và redirect ngoài `allowed_url_prefixes` của Task Lease bị chặn tức thì (`url_blocked_by_lease`).
> - **100% Employee Control / Nhân viên toàn quyền kiểm soát**: Biểu tượng System Tray cho phép **Pause / Resume / Stop Current Task (< 500ms) / Quit** bất cứ lúc nào.

---

## 1. Prerequisites / Yêu cầu cài đặt

1. **Python 3.11+** trên Windows 10/11 (khuyến nghị tích chọn *"Add python.exe to PATH"*).
2. Cài đặt thư viện riêng cho máy trạm Windows và trình duyệt Chromium của Playwright:

```powershell
# PowerShell (tại thư mục gốc chứa pb_runner)
python -m venv .venv-runner
.\.venv-runner\Scripts\Activate.ps1
pip install -r pb_runner\requirements-win.txt
python -m playwright install chromium
```

---

## 2. Create Dedicated Chrome Profile & Sign In Once / Tạo Profile Chrome riêng & Đăng nhập Web AE 1 lần

Để không bao giờ khóa hoặc xung đột với Chrome cá nhân, hãy tạo thư mục profile tự động hóa riêng `%LOCALAPPDATA%\PB-Chrome-Profile` và đăng nhập Web AE / SSO một lần:

```powershell
# 1. Tạo thư mục profile riêng (chỉ cần làm 1 lần)
New-Item -ItemType Directory -Force -Path "$env:LOCALAPPDATA\PB-Chrome-Profile" | Out-Null

# 2. Mở Chrome bằng profile riêng để đăng nhập Web AE / SSO
& "$env:ProgramFiles\Google\Chrome\Application\chrome.exe" `
  --user-data-dir="$env:LOCALAPPDATA\PB-Chrome-Profile" `
  "https://ae.internal.local/"
```

*(Nếu Chrome cài theo user, dùng `"$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe"`.)*

- Đăng nhập hệ thống Web AE / SSO bình thường để lưu cookie phiên vào profile riêng.
- **Quan trọng / Important**: Sau khi đăng nhập xong, **đóng cửa sổ Chrome automation đó lại** trước khi chạy workflow tự động (nếu vẫn để mở, `pb_runner` sẽ trả mã lỗi an toàn `chrome_profile_locked` thay vì tắt Chrome).

> **Tùy chọn nâng cao — Loopback CDP (`cdp_attach_localhost`)**: Nếu cần gắn vào một phiên Chrome đang mở sẵn, chỉ khởi chạy với `--remote-debugging-address=127.0.0.1 --remote-debugging-port=9222 --user-data-dir="%LOCALAPPDATA%\PB-Chrome-Profile"`. `pb_runner` **chỉ chấp nhận** địa chỉ loopback (`127.0.0.1`, `localhost`, `[::1]`) và chỉ đóng đúng tab mới do task tạo ra.

---

## 3. Enroll Workstation with Single-Use `pb_enr_*` Token / Đăng ký máy trạm bằng mã `pb_enr_*` dùng 1 lần

1. **Admin hoặc PM** tạo mã đăng ký dùng 1 lần (`pb_enr_...`, hiệu lực ngắn hạn) trên Project-Brain Server cho đúng Sub-Project.
2. Trên máy Windows, chạy lệnh đăng ký runner (ví dụ server LAN `http://192.168.80.70:8090` hoặc `https://pb.internal.local`):

```powershell
$env:PB_RUNNER_ENROLLMENT_TOKEN = "pb_enr_REPLACE_WITH_ONE_TIME_TOKEN"
python -m pb_runner.runner --enroll `
  --server-url "https://pb.internal.local" `
  --display-name "WIN-QA-01"
```

*(Tùy chọn bổ sung: `--config <path\to\config.json>`, `--client-id <slug>`.)*

3. Runner nhận token `pb_cli_...` (lưu an toàn tại cấu hình cục bộ) và vào trạng thái **`pending_approval`** (chưa nhận bất kỳ task nào).
4. **Admin / PM** vào Project-Brain phê duyệt client (`Approve`), đồng thời khóa cứng:
   - `allowed_projects`: danh sách Sub-Project được phép chạy.
   - `allowed_url_prefixes`: danh sách URL gốc được phép truy cập (ví dụ `["https://ae.internal.local/app/"]`).

---

## 4. Run Outbound-Only Runner / Khởi chạy Runner (Chỉ kết nối Outbound)

```powershell
python -m pb_runner.runner --server-url "https://pb.internal.local"
```

*(Tùy chọn bổ sung: `--config <path>`, `--transport auto|ws|poll`, `--paused`, `--log-level INFO`.)*

- **Transport**: Ưu tiên WebSocket outbound (`/ws/clients/connect`, xác thực bằng header `Authorization: Bearer pb_cli_...` hoặc auth frame trong 5 giây đầu — **không bao giờ** gắn token trên query string `?token=`). Nếu proxy chặn WebSocket, runner tự động chuyển sang HTTP Long-Poll (`/workflows/clients/{client_id}/poll`).
- **Auth Mode mặc định**: `existing_profile` (sử dụng cookie trong `%LOCALAPPDATA%\PB-Chrome-Profile`). Chế độ `project_session_config` được dành sẵn cho **Phase 4 Session Vault** và hiện trả mã `400 feature_not_enabled`.

---

## 5. System Tray Controls / Điều khiển trên thanh System Tray

Khi chạy trên Windows, biểu tượng `Project-Brain Runner` xuất hiện ở góc phải thanh Taskbar:

| Màu / Color | Trạng thái / Status | Ý nghĩa / Meaning |
|---|---|---|
| Xanh lá / Green | `Connected` | Đã kết nối, sẵn sàng nhận task trong phạm vi được duyệt. |
| Vàng / Amber | `Paused` | Đã tạm dừng — Server **ngừng giao task mới** ngay lập tức (không mất đăng ký). |
| Xanh dương / Blue | `Busy` | Đang thực thi task Web AE. |
| Đỏ / Red | `Disconnected` | Mất kết nối hoặc đang kết nối lại tới Server. |

Nhấp chuột phải vào biểu tượng Tray:
- **Pause Runner / Resume Runner**: Tạm dừng hoặc tiếp tục nhận task bất cứ lúc nào khi bạn đang cần dùng máy.
- **Stop Current Task**: Dừng khẩn cấp task đang chạy và đóng trình duyệt tự động hóa trong `< 500ms`.
- **Quit**: Thoát runner an toàn.

*(Trên Linux hoặc chế độ không có GUI/Tray, `pb_runner` tự động chuyển sang điều khiển CLI tương tác: `[p]` pause/resume, `[s]` stop task, `[t]` status, `[q]` quit.)*

---

## 6. Troubleshooting / Xử lý sự cố thường gặp

### 6.1 `chrome_profile_locked`
- **Triệu chứng / Symptom**: Task thất bại với mã `chrome_profile_locked`:
  > *"Dedicated Chrome automation profile is currently open/locked. Close the automation Chrome window and retry."*
- **Nguyên nhân / Cause**: Cửa sổ Chrome đang mở thư mục `%LOCALAPPDATA%\PB-Chrome-Profile` (tồn tại `SingletonLock`, `SingletonCookie`, hoặc `lockfile` đang khóa). Vì lý do an toàn, `pb_runner` **tuyệt đối không chạy `taskkill`** để tắt Chrome của bạn.
- **Cách khắc phục / Fix**:
  1. Đóng cửa sổ Chrome đang dùng profile `PB-Chrome-Profile` (không cần đóng Chrome cá nhân của bạn).
  2. Chạy lại bước workflow (hoặc chuyển sang chiến lược `cdp_attach_localhost` với `--remote-debugging-address=127.0.0.1 --remote-debugging-port=9222` nếu cần giữ cửa sổ mở).

### 6.2 `url_blocked_by_lease`
- **Nguyên nhân / Cause**: URL đích hoặc một redirect HTTP 30x / JS / popup nằm ngoài `allowed_url_prefixes` đã ký trong Task Lease (hoặc trỏ tới địa chỉ cấm như IMDS `169.254.169.254`, `file://`, wildcard `*`, `..`).
- **Cách khắc phục / Fix**: Nhờ Admin/PM kiểm tra và bổ sung đúng origin + path prefix hợp lệ của Web AE vào `allowed_url_prefixes` của client.

### 6.3 Internal TLS CA / Chứng chỉ HTTPS nội bộ (`wss://` / `https://`)
- Nếu máy chủ Project-Brain LAN dùng chứng chỉ nội bộ (Internal Enterprise CA), xuất file Root CA `.pem` và thiết lập biến môi trường trước khi chạy runner:

```powershell
# PowerShell: trỏ Python websockets & httpx tới Internal CA bundle
$env:SSL_CERT_FILE = "C:\ProgramData\ProjectBrain\internal-ca.pem"
$env:REQUESTS_CA_BUNDLE = $env:SSL_CERT_FILE
python -m pb_runner.runner --server-url "https://pb.internal.local"
```

- Với môi trường PoC trong VLAN kín (ví dụ `192.168.80.0/24`) chưa cấu hình TLS, có thể chạy tạm `http://192.168.80.70:8090` (`ws://`) theo chính sách mạng nội bộ ODC; luôn ưu tiên `https://` / `wss://` kèm Internal CA khi triển khai chính thức.

### 6.4 `feature_not_enabled`
- Nếu bước workflow chọn `auth_mode: "project_session_config"`, runner sẽ từ chối với lỗi `feature_not_enabled` (*"project_session_config requires Phase 4 Session Vault enabled"*). Hãy giữ `auth_mode: "existing_profile"` ở Phase 2–3.
