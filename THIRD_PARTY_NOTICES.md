# Danh Mục Thông Báo & Giấy Phép Bên Thứ Ba (`THIRD_PARTY_NOTICES.md`)

**Bản quyền phần mềm chính:** `Copyright © 2025-2026 LÊ QUYẾT CHIẾN. All Rights Reserved.`
**Giấy phép phần mềm chính:** `LicenseRef-ProjectBrain-Proprietary` (xem [`LICENSE`](LICENSE) và [`NOTICE`](NOTICE)).

Tài liệu này liệt kê các thành phần mã nguồn mở bên thứ ba được tích hợp, kế thừa hoặc khai báo làm phụ thuộc trong **`pyproject.toml`** và **`src/projectbrain/server/static/vendor/`**, nhằm đảm bảo vệ sinh giấy phép nguồn mở (open-source license hygiene) khi lưu hành **Project-Brain / Project-Brain GES** hợp pháp tại Việt Nam.

> **Lưu ý:** Phiên bản và giấy phép của các gói Python dưới đây được đối chiếu từ `pyproject.toml` và metadata môi trường triển khai (`.venv`) tại thời điểm lập tài liệu. Khi nâng cấp phụ thuộc, Đơn vị triển khai cần rà soát lại SBOM (Software Bill of Materials) và thông báo giấy phép đi kèm từng gói cài đặt.

---

## 1. Thành Phần Nguồn Mở Kế Thừa Trực Tiếp (Attribution Bắt Buộc)

| Thành phần | Bản quyền / Tác giả | Giấy phép | Nguồn gốc | Ghi chú tuân thủ |
| :--- | :--- | :--- | :--- | :--- |
| **OpenMemory** *(Long-Term Memory Engine for AI Systems)* | `Copyright 2025 nullure` | **Apache-2.0** | https://github.com/caviraoss/OpenMemory | Bảo toàn nguyên văn thông báo gốc trong tệp [`NOTICE`](NOTICE) theo Điều 4(d) của Apache License 2.0; các sửa đổi và kiến trúc mở rộng đã được nêu rõ theo Điều 4(b). |

---

## 2. Phụ Thuộc Python Lõi (`[project.dependencies]` trong `pyproject.toml`)

| Gói (Package) | Ràng buộc (`pyproject.toml`) | Giấy phép đã xác minh | Nhóm giấy phép / Lưu ý pháp lý |
| :--- | :--- | :--- | :--- |
| `fastapi` | *(unpinned)* | MIT | Permissive — giữ nguyên thông báo bản quyền. |
| `uvicorn` | *(unpinned)* | BSD-3-Clause | Permissive — không sử dụng tên tác giả để quảng bá. |
| `pydantic` | *(unpinned)* | MIT | Permissive. |
| `numpy` | *(unpinned)* | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 | Permissive (nhiều thành phần tích hợp). |
| `httpx` | *(unpinned)* | BSD-3-Clause | Permissive. |
| `google-api-python-client` | `>=2.0` | Apache-2.0 | Permissive — tuân thủ ghi nhận NOTICE nếu tái phân phối. |
| `google-auth` | `>=2.0` | Apache-2.0 | Permissive. |
| `notion-client` | `>=2.0` | MIT | Permissive. |
| `msal` | `>=1.0` | MIT | Permissive. |
| `PyGithub` | `>=2.0` | **LGPL-3.0** *(classifier: LGPL)* | **Lưu ý LGPL:** Sử dụng dưới dạng thư viện liên kết động/import độc lập (`pip`). Không sao chép/sửa mã nguồn PyGithub vào mã độc quyền; nếu đóng gói nhị phân tĩnh (bundle/container), cần bảo đảm người dùng cuối có thể thay thế thư viện và kèm thông báo LGPL. |
| `beautifulsoup4` | `>=4.0` | MIT | Permissive. |
| `pypdf` | `>=4.0` | BSD-3-Clause | Permissive. |
| `mammoth` | `>=1.6` | BSD-2-Clause | Permissive. |
| `markdownify` | `>=0.11` | MIT | Permissive. |
| `openai` | `>=1.0` | Apache-2.0 | Permissive. |
| `psycopg2-binary` | `>=2.9.0` | **LGPL-3.0 with OpenSSL exception** | **Lưu ý LGPL:** Liên kết động làm driver PostgreSQL chuẩn (`import psycopg2`). Giữ nguyên thông báo bản quyền LGPL và điều khoản ngoại lệ khi đóng gói triển khai; không sửa đổi nội bộ gói. |
| `python-dotenv` | `>=1.0.0` | BSD-3-Clause | Permissive. |
| `pyyaml` | `>=6.0` | MIT | Permissive. |
| `mcp` | `>=1.2.0,<2.0.0` | MIT | Permissive. |
| `google-genai` | `>=0.3.0` | Apache-2.0 | Permissive. |
| `pillow` | `>=10.0` | MIT-CMU | Permissive (Historical Permission Notice and Disclaimer). |
| `tenacity` | `>=8.2` | Apache-2.0 | Permissive. |
| `openpyxl` | `>=3.1.0` | MIT | Permissive. |
| `python-docx` | `>=1.1.0` | MIT | Permissive. |
| `pdfplumber` | `>=0.11.0` | MIT | Permissive (phụ thuộc `pdfminer.six` MIT). |
| `python-pptx` | `>=1.0.0` | MIT | Permissive. |
| `networkx` | `>=3.0` | BSD-3-Clause | Permissive. |
| `graphifyy` | `>=0.3.28` | Apache-2.0 | Permissive. |
| `defusedxml` | `>=0.7.1` | PSFL | Permissive (Python Software Foundation License). |
| `jsonschema` | `>=4.21` | MIT | Permissive. |
| `websockets` | `>=12.0` | BSD-3-Clause | Permissive. |

---

## 3. Một Số Phụ Thuộc Chuyển Tiếp Trọng Yếu (Transitive Runtime Dependencies)

Các thư viện bảo mật, HTTP và phân tích cú pháp tiêu biểu xuất hiện trong môi trường chạy:

| Gói (Package) | Giấy phép đã xác minh | Ghi chú |
| :--- | :--- | :--- |
| `starlette` | BSD-3-Clause | Nền tảng ASGI của FastAPI. |
| `anyio` | MIT | Trừu tượng hóa async I/O. |
| `click` | BSD-3-Clause | Hỗ trợ CLI. |
| `cryptography` | Apache-2.0 OR BSD-3-Clause | Thư viện mật mã chọn dùng theo giấy phép Apache-2.0 hoặc BSD-3-Clause. |
| `lxml` | BSD-3-Clause | Phân tích XML/HTML hiệu năng cao. |
| `pdfminer.six` | MIT | Nền tảng trích xuất văn bản PDF cho `pdfplumber`. |

---

## 4. Phụ Thuộc Tùy Chọn (`[project.optional-dependencies]`)

Các gói dưới đây **không được cài đặt mặc định**; chỉ được cài khi Đơn vị triển khai chủ động chọn extra tương ứng (`ocr`, `ocr-cpu`, `ocr-gpu`, `ocr-onnx`, `ocr-onnx-gpu`, `graphify-gpu`, `graphify-cuda`). Đơn vị triển khai cần kiểm tra điều khoản giấy phép thực tế của từng gói trước khi phân phối thương mại kèm extras:

| Gói (Package) | Extra liên quan | Giấy phép thượng nguồn tham khảo | Lưu ý tuân thủ quan trọng |
| :--- | :--- | :--- | :--- |
| `pymupdf` | `ocr`, `ocr-cpu`, `ocr-gpu`, `ocr-onnx`, `ocr-onnx-gpu` | **AGPL-3.0-or-later** *(hoặc Commercial License của Artifex)* | **Cảnh báo Copyleft (AGPL):** Chỉ cài đặt khi chấp nhận điều khoản AGPL-3.0 (bao gồm công bố mã nguồn dịch vụ qua mạng theo Điều 13 AGPL-3.0 nếu áp dụng) **hoặc** đã mua giấy phép thương mại riêng từ Artifex Software. Có thể loại bỏ nếu chỉ dùng `pdfplumber`/`pypdf`. |
| `paddleocr` | `ocr`, `ocr-cpu`, `ocr-gpu` | Apache-2.0 | Permissive; lưu ý kiểm tra điều khoản riêng của các trọng số mô hình tải về (nếu có). |
| `paddlepaddle` / `paddlepaddle-gpu` | `ocr`, `ocr-cpu`, `ocr-gpu` | Apache-2.0 | Permissive; GPU build có thể phụ thuộc thư viện runtime của nhà cung cấp phần cứng (NVIDIA). |
| `rapidocr-onnxruntime` | `ocr-onnx`, `ocr-onnx-gpu` | Apache-2.0 | Permissive. |
| `onnxruntime` / `onnxruntime-gpu` | `ocr-onnx`, `ocr-onnx-gpu` | MIT | Permissive; GPU build phụ thuộc CUDA/cuDNN (giấy phép độc quyền NVIDIA). |
| `torch` | `graphify-gpu`, `graphify-cuda` | BSD-3-Clause | Permissive (không tính CUDA runtime của NVIDIA). |
| `sentence-transformers` | `graphify-gpu`, `graphify-cuda` | Apache-2.0 | Permissive; kiểm tra giấy phép từng model embedding tải về (Hugging Face / local mirror). |
| `scipy` | `graphify-gpu`, `graphify-cuda` | BSD-3-Clause | Permissive. |
| `cugraph-cu12`, `cudf-cu12` | `graphify-cuda` | Apache-2.0 *(NVIDIA RAPIDS)* | Permissive đối với mã RAPIDS; CUDA Toolkit/Driver chịu EULA riêng của NVIDIA. |

---

## 5. Công Cụ Đóng Gói & Kiểm Thử (Build & Test Tooling)

| Gói (Package) | Vai trò | Giấy phép |
| :--- | :--- | :--- |
| `hatchling` | Build backend (`[build-system]`) | MIT |
| `pytest` | Khung kiểm thử tự động | MIT |

---

## 6. Tài Nguyên Giao Diện Nội Bộ (`src/projectbrain/server/static/vendor/`)

Toàn bộ giao diện Web Console của Project-Brain GES hoạt động **100% air-gap / zero-CDN**, không tải thư viện hay font từ máy chủ bên ngoài:

| Tệp trong `static/vendor/` | Nguồn gốc / Phiên bản | Giấy phép | Ghi chú tuân thủ |
| :--- | :--- | :--- | :--- |
| `vis-network.min.js` | `vis-network` v10.3.1 (`https://visjs.github.io/vis-network/`) — © 2011–2017 Almende B.V; © 2017–2019 visjs contributors | **Dual: Apache-2.0 OR MIT** | Project-Brain phân phối lại theo giấy phép **MIT / Apache-2.0** (chấp nhận cả hai thông báo gốc trong phần đầu tệp). |
| `dompurify.min.js` | **ProjectBrain v3.1 Vendored Offline Strict HTML Sanitizer** *(API tương thích DOMPurify)* | **Proprietary (`LicenseRef-ProjectBrain-Proprietary`)** | Mã nguồn nội bộ không phụ thuộc thư viện ngoài, sử dụng `DOMParser` chuẩn của trình duyệt và allowlist nghiêm ngặt (không phải gói Cure53 DOMPurify từ bên thứ ba). |
| `airgap-icons.css` | **ProjectBrain Air-Gap Offline Typography & Icon Stylesheet (`INV-WF-12`)** | **Proprietary (`LicenseRef-ProjectBrain-Proprietary`)** | Chứa biểu tượng SVG nội tuyến (`data:image/svg+xml`) và stack font hệ thống cục bộ; không đóng gói tệp webfont `.woff2` của FontAwesome hay CDN ngoài. |
| `fonts/README.md` | Hướng dẫn tự lưu trữ font tùy chọn cho môi trường ODC | Nội bộ (`LicenseRef-ProjectBrain-Proprietary`) | Mặc định **không đóng gói tệp `.woff2` bên thứ ba**. Nếu Đơn vị triển khai tự bổ sung IBM Plex Sans, Plus Jakarta Sans hoặc JetBrains Mono, vui lòng giữ nguyên giấy phép font tương ứng (thường là SIL Open Font License 1.1). |

---

## 7. Lưu Ý Về Thành Phần Không Đóng Gói Kèm (External / Runtime Only)

- Các **mô hình ngôn ngữ lớn (LLM)**, **engine OCR cục bộ**, hoặc **công cụ phía máy trạm** (ví dụ: Ollama, vLLM, LM Studio, `codevista`, Google Chrome trên máy trạm `pb_runner`) **không thuộc bản phân phối mã nguồn Project-Brain GES** và chịu sự điều chỉnh của giấy phép/điều khoản riêng từ nhà cung cấp tương ứng.
- Nếu Đơn vị triển khai phát hiện bất kỳ sai lệch nào trong danh mục giấy phép hoặc cần đối chiếu hồ sơ nguồn mở trước khi phân phối nội bộ/thương mại, vui lòng liên hệ Chủ sở hữu theo thông tin tại `SECURITY.md` / `LICENSE`.
