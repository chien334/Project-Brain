# Kế hoạch Kiến trúc & Đồ thị Tác vụ (Disjoint-File Task DAG): DMS v2 & Bộ Công cụ Chuyên biệt cho Stakeholders (`v3.1.0`)

> **Plan ID**: `PLAN-DOC-VER-STAKEHOLDER-V31`  
> **Target Release**: Project-Brain `v3.1.0`  
> **Status**: `READY FOR STAGE 3 EXECUTION (Strictly Plan Mode — Zero Code Modified)`  
> **Condition Precedent**: [`SPEC-DOC-VER-STAKEHOLDER-01` (`v1.3 — APPROVED`)](file:///Users/macbbook/SourceCodes/Project-Brain/docs/specs/doc-versioning-and-stakeholder-suite.spec.md)  
> **Workspace Root**: `/Users/macbbook/SourceCodes/Project-Brain`  
> **Companion Artifacts**: [`tasks/plan.md`](file:///Users/macbbook/SourceCodes/Project-Brain/tasks/plan.md) · [`tasks/todo.md`](file:///Users/macbbook/SourceCodes/Project-Brain/tasks/todo.md)

---

## 1. Tổng quan Kiến trúc & Nguyên tắc Bất biến (Architectural Guarantees)

Kế hoạch này cụ thể hóa toàn bộ **8 module không chu trình (`M1..M8`)**, **15 khoảng trống (`GAP-01..GAP-15`)**, **5 quyết định đã khóa (`Q1..Q5`)**, và **35 tiêu chí nghiệm thu (`AC-*`)** của Đặc tả `v1.3` thành **24 tác vụ nguyên tử (`TASK-V31-01` .. `TASK-V31-24`)** và **5 cột mốc kiểm chứng (`CP-1` .. `CP-5`)** xuyên suốt **3 Waves**.

### 1.1 Sáu Bất biến Kiến trúc Không thể Thỏa hiệp
1. **Strict Disjoint-File Invariant trong mọi `parallel_group`**: Không có hai tác vụ nào chạy song song trong cùng một `parallel_group` được phép chỉnh sửa cùng một tệp tin. Mọi điểm hội tụ (DB schema `014`, contracts `v31_contracts.py`, middleware `api.py`, SPA shell `index.html`/`app.js`) được cô lập vào các tác vụ tuần tự hoặc cơ chế dynamic router registration an toàn.
2. **Router Auto-Mount không xung đột (`server/api.py`)**: `TASK-V31-06` sở hữu duy nhất `server/api.py`, bổ sung hàm `_include_optional_v31_routers(app)` nạp động 5 router mới (`docs_governance`, `ba`, `qa_uat`, `learning`, `portal`) qua `importlib` khi tệp tuyến đường tương ứng đã tồn tại. Nhờ đó, `TASK-V31-07`, `TASK-V31-14`, `TASK-V31-15`, `TASK-V31-16`, `TASK-V31-21` chạy song song hoàn toàn mà **không bao giờ chạm vào `server/api.py`**, còn `TASK-V31-24` kiểm chứng tất cả 5 router đều được nạp thành công (0 `ImportError`).
3. **Đồng bộ Multi-DB 3 tầng & Cấm Cross-DB SQL JOIN**:
   - `_MASTER_ONLY_TABLES`: `account_persona_profiles`, `document_templates`, `project_governance_policies`.
   - `_PROJECT_ROOT_TABLES`: toàn bộ 15 bảng project-root mới (gồm 4 bảng `M8`) + **`v3_rca_incidents`** hợp nhất (gỡ bỏ khỏi `_PROJECT_NO_BRANCH_TABLES` và `_TENANT_COMMON_STATEMENTS`).
   - `_TENANT_COMMON_STATEMENTS`: nâng cấp `document_versions` với `UNIQUE(project_id, source_id, branch, doc_key, version)` và bổ sung cột mới **SAU** `resolved_tier` trên PG overlay view kèm `AND b.source_id = r.source_id`.
   - **Tuyệt đối không** viết SQL `JOIN` xuyên tầng giữa `_MASTER_ONLY_TABLES` và `_PROJECT_ROOT_TABLES` — luôn chạy 2 truy vấn riêng và ghép trong Python; mọi thao tác theo ID đều cưỡng chế `WHERE id = ? AND project_id = ?`.
4. **Hợp đồng Phụ thuộc Một chiều (Strictly Acyclic Contracts)**: Đặt `AuditHook`, `LearnedRulesProvider`, và `UATStatusProvider` tại [`src/projectbrain/graphify_engine/v31_contracts.py`](file:///Users/macbbook/SourceCodes/Project-Brain/src/projectbrain/graphify_engine/v31_contracts.py) (`TASK-V31-02`) kèm `TrackerBridgePlugin` ABC tại [`src/projectbrain/plugins/base.py`](file:///Users/macbbook/SourceCodes/Project-Brain/src/projectbrain/plugins/base.py) để các module `M1..M8` giao tiếp qua Protocol/Registry mà không tạo chu trình import.
5. **Khóa Bảo mật & Chính sách `Q1..Q4` từ ngày đầu**:
   - **Q1 (Mandatory Approval + Legacy Compat Guard)**: `require_doc_approval=true` mặc định cho Web UI (`auth_method == "session"`), môi trường bật `PB_REQUIRE_REST_AUTH=true`/`PB_REQUIRE_DOC_APPROVAL=true`, và dự án mới khởi tạo khi có auth/env; giữ 100% tương thích ngược cho `228+` baseline tests gọi không kèm auth.
   - **Q2 (Local Blob Jail)**: Lưu file gốc cục bộ trong `.projectbrain/doc_blobs/<sanitized_project_id>/` với kiểm tra `is_relative_to()` + `not is_symlink()`.
   - **Q3 & Q4 (`client` / `portal:only` Least Privilege)**: Tài khoản `reader` chưa có hồ sơ `account_persona_profiles` mặc định ánh xạ sang `client` (`portal:only`); áp dụng default-deny trên cả REST & MCP, **gỡ `/kb/exports/*`**, chỉ mở danh sách GET đã duyệt + đúng 3 POST trong `_CLIENT_ALLOWED_WRITE_PATTERNS` (`comments`, `learning/feedback`, `portal/uat/cycles/{id}/client-signoff` bất biến `409`).
6. **Quy mô Tác vụ Chuẩn (`S`/`M` — Tối đa `5` tệp mã nguồn / tác vụ)**: Không có tác vụ `L`/`XL`. Mọi tác vụ đều có lệnh `pytest` kiểm chứng độc lập và cột mốc `CP-1..CP-5` sau mỗi 2–4 tác vụ.

---

## 2. Sơ đồ Phụ thuộc & Sóng Triển khai (Condition-Based Task DAG)

```mermaid
flowchart TD
    subgraph W1 ["Wave 1: Enterprise DMS v2, Governance & Document Hub UI (M1, M2, M3)"]
        T01["TASK-V31-01 (SEQ): Migration 014, core/db.py, tenant_manager.py, pyproject.toml"]
        T02["TASK-V31-02 (SEQ): v31_contracts.py, plugins/base.py, security_guards.py"]

        subgraph PG1 ["Parallel Group: WAVE1-ENGINES (Disjoint)"]
            T03["TASK-V31-03: M1 doc_versioning.py"]
            T04["TASK-V31-04: M2 doc_governance.py"]
            T05["TASK-V31-05: store.py, kb_linker.py, doc_synthesizer.py"]
        end

        CP1{{"CP-1: Migration 014 + Wave 1 Engines + 228 Baseline"}}

        T06["TASK-V31-06 (SEQ): Security & IAM Gate (api.py, routes/auth.py)"]

        subgraph PG2 ["Parallel Group: WAVE1-API-UI (Disjoint)"]
            T07["TASK-V31-07: DMS Routes (sources.py, docs_governance.py, graphify.py)"]
            T08["TASK-V31-08: SPA ES Module Bridge (dompurify, workbench_bridge, persona_nav, index.html, app.js)"]
        end

        T09["TASK-V31-09 (SEQ): M3 Document Hub UI (doc_hub.js, doc_diff_viewer.js, style.css)"]
        CP2{{"CP-2: Wave 1 Sign-Off (AC-DMS-01..09, AC-SEC-01..06)"}}
    end

    subgraph W2 ["Wave 2: BA/RTM, QC/UAT & M8 AI Self-Learning (M4, M5, M8)"]
        subgraph PG3 ["Parallel Group: WAVE2-ENGINES (Disjoint)"]
            T10["TASK-V31-10: M4 ba_rtm.py"]
            T11["TASK-V31-11: M5 qc_uat.py, brain_consumer_plugins.py, etl_and_flow_plugins.py"]
            T12["TASK-V31-12: M8 learning_engine.py, memory/hsg.py"]
            T13["TASK-V31-13: tracker_bridges.py, builtins/__init__.py, routes/plugins_v3.py"]
        end

        CP3{{"CP-3: Wave 2 Engines & Trackers Green"}}

        subgraph PG4 ["Parallel Group: WAVE2-APIS (Disjoint)"]
            T14["TASK-V31-14: M4 routes/ba.py"]
            T15["TASK-V31-15: M5 routes/qa_uat.py"]
            T16["TASK-V31-16: M8 routes/learning.py, ai/runtime_settings.py"]
        end

        subgraph PG5 ["Parallel Group: WAVE2-UI (Disjoint)"]
            T17["TASK-V31-17: M4 BA UI (ba_workspace, ba_rtm, spec_studio)"]
            T18["TASK-V31-18: M5 QC UI (qc_workbench, qc_uat, qc_rca)"]
            T19["TASK-V31-19: M8 Learning UI (learning_hub, feedback_widget)"]
        end

        CP4{{"CP-4: Wave 2 Sign-Off (AC-BA-01..04, AC-QC-01..04, AC-LEARN-01..05)"}}
    end

    subgraph W3 ["Wave 3: PM Release Hub, Client Portal, MCP/CLI & Release Gate (M6, M7)"]
        subgraph PG6 ["Parallel Group: WAVE3-BACKEND (Disjoint)"]
            T20["TASK-V31-20: M6 pm_release.py, routes/pm.py, routes/kb.py"]
            T21["TASK-V31-21: M7 routes/portal.py, master_topology.py, hub_bootstrap.py"]
        end

        subgraph PG7 ["Parallel Group: WAVE3-PARITY-UI (Disjoint)"]
            T22["TASK-V31-22: MCP & CLI Parity (ai/mcp.py, main.py)"]
            T23["TASK-V31-23: M6/M7 UI, i18n & Final SPA Wiring"]
        end

        T24["TASK-V31-24 (SEQ): Security Attack Suite, Multi-DB & 35-AC E2E Gate"]
        CP5{{"CP-5: Final v3.1.0 Release Gate (35/35 ACs + 228+ Regression)"}}
    end

    T01 --> T02
    T02 --> T03
    T02 --> T04
    T02 --> T05
    T03 --> CP1
    T04 --> CP1
    T05 --> CP1
    CP1 --> T06
    T06 --> T07
    T06 --> T08
    T07 --> T09
    T08 --> T09
    T09 --> CP2

    CP2 --> T10
    CP2 --> T11
    CP2 --> T12
    CP2 --> T13
    T10 --> CP3
    T11 --> CP3
    T12 --> CP3
    T13 --> CP3

    CP3 --> T14
    CP3 --> T15
    CP3 --> T16
    T14 --> T17
    T15 --> T18
    T16 --> T19
    T17 --> CP4
    T18 --> CP4
    T19 --> CP4

    CP4 --> T20
    CP4 --> T21
    T20 --> T22
    T21 --> T22
    T20 --> T23
    T21 --> T23
    T22 --> T24
    T23 --> T24
    T24 --> CP5
```

---

## 3. Hợp đồng Giao diện Khóa Chặt (`TASK-V31-02` Locked Contracts)

### 3.1 `src/projectbrain/graphify_engine/v31_contracts.py` (Strictly Acyclic Protocols)
Để bảo đảm đồ thị phụ thuộc `M1..M8` 100% không chu trình, `TASK-V31-02` khóa trước 3 giao thức lõi kèm registry singleton nhẹ (tương tự `PluginRegistry` nhưng chuyên cho inter-module hooks):

```python
from __future__ import annotations
from abc import ABC, abstractmethod
from typing import Any, Callable, Dict, List, Optional

class AuditHook(ABC):
    """M2 (doc_governance.py) implements; M1, M4, M5, M6, M7, M8 invoke."""
    @abstractmethod
    def record_audit(
        self,
        *,
        project_id: str,
        entity_type: str,
        entity_key: str,
        action: str,
        actor_username: str = "system",
        actor_role: str = "system",
        actor_persona: str = "developer",
        auth_method: str = "internal",
        source_id: str = "__default__",
        branch: str = "main",
        version: Optional[str] = None,
        status: str = "success",
        summary: str = "",
        before_state: Optional[Dict[str, Any]] = None,
        after_state: Optional[Dict[str, Any]] = None,
        credential_id: Optional[str] = None,
        ip_address: Optional[str] = None,
        user_agent: Optional[str] = None,
    ) -> str:
        """Append hash-chained record into governance_audit_logs and return audit_id."""

class LearnedRulesProvider(ABC):
    """M8 (learning_engine.py) implements; ai/runtime_settings.py, routes/pm.py, brain.oracle invoke."""
    @abstractmethod
    async def retrieve_matching_rules(
        self,
        *,
        project_id: str,
        query: str,
        source_id: Optional[str] = None,
        doc_key: Optional[str] = None,
        persona: Optional[str] = None,
        visibility_filter: Optional[str] = None,  # "client_visible" for portal/client_summary
        top_k: int = 5,
    ) -> List[Dict[str, Any]]:
        """Return matching active learned rules with attribution metadata."""

    @abstractmethod
    def format_nonce_prompt_block(self, rules: List[Dict[str, Any]]) -> tuple[str, str]:
        """Return (nonce, '<pb_learned_rules_{nonce}>...</pb_learned_rules_{nonce}>') non-authoritative block."""

    @abstractmethod
    async def handle_document_mutated(
        self,
        *,
        project_id: str,
        doc_key: str,
        source_id: str = "__default__",
        branch: str = "main",
        changed_unit_sha256s: Optional[List[str]] = None,
        reason: str = "doc_version_changed",
    ) -> Dict[str, Any]:
        """Mark anchored rules needs_revalidation and execute 3-step Full HSG Purge."""

class UATStatusProvider(ABC):
    """M5 (qc_uat.py) implements; M4 (ba_rtm.py) and M6 (pm_release.py) consume."""
    @abstractmethod
    def get_requirement_uat_summary(
        self,
        *,
        project_id: str,
        branch: str = "main",
        requirement_ids: Optional[List[str]] = None,
    ) -> Dict[str, Dict[str, Any]]:
        """Map requirement_id -> {latest_status, pass_count, fail_count, blocked_count, cycle_code}."""

    @abstractmethod
    def get_release_uat_metrics(
        self,
        *,
        project_id: str,
        release_tag: Optional[str] = None,
        branch: str = "main",
    ) -> Dict[str, Any]:
        """Return P0..P3 pass rates, blocked_pct, QC signoff & Client UAT signoff summary."""
```

### 3.2 `src/projectbrain/plugins/base.py` (`TrackerBridgePlugin` Extension)
- Bổ sung `PluginCategory.TRACKER_BRIDGE = "tracker_bridge"`.
- Bổ sung `TrackerBridgePlugin(BasePlugin)` với các method trừu tượng: `create_issue(project_id, payload) -> Dict`, `update_issue(project_id, external_ref, payload) -> Dict`, `verify_webhook(headers, raw_body, secret) -> bool`, `parse_webhook(headers, payload) -> Dict` (trả chuẩn `{event_type, external_ticket_ref, status, is_resolved, fix_commit_sha}`).

### 3.3 `src/projectbrain/server/security_guards.py` (Boundary Defense Utilities)
- `validate_doc_key(doc_key)` (`^[a-z0-9][a-z0-9_-]{0,127}$`) & `validate_doc_version(version)` (`^v[0-9]+(?:\.[0-9]+)*$`) → HTTP `400`.
- `validate_upload_bytes(filename, data, max_pdf_pages=500)` & `validate_zip_archive(zip_bytes, max_uncompressed_bytes=100*1024*1024, max_ratio=20.0)` → chống magic-byte spoofing & ZIP bomb.
- `resolve_project_jailed_path(base_root, project_id, relative_name)` → cưỡng chế `resolved.is_relative_to(project_root)` & `not resolved.is_symlink()` cho `.projectbrain/doc_blobs/<sanitized_project_id>/` và `docs/kb/<sanitized_project_id>/exports/`.
- `_validate_outbound_url(url, allow_private_env="PB_ALLOW_PRIVATE_TRACKER_URLS")` → ép `https://`, phân giải DNS chặn Private/Loopback/Link-Local/IMDS (`169.254.169.254`), `follow_redirects=False`.
- `verify_hmac_webhook(raw_body, signature_header, timestamp_header, nonce_header, secret, max_skew_seconds=300)` → HMAC-SHA256 constant-time + TTL nonce cache.
- `encrypt_secret(value)` / `decrypt_secret(ciphertext)` dùng `PB_SECRET_KEY` (Fernet/AES-GCM fallback HMAC-authenticated XOR nếu không cài `cryptography`, ưu tiên `cryptography.fernet` khi có) + `sanitize_spreadsheet_cell(value)` (chèn tiền tố `'` cho `=`, `+`, `-`, `@`, `\t`, `\r`).
- `SlidingWindowRateLimiter` theo `(username_or_ip, route_bucket)` phục vụ upload/AI/export & 3 POST của `client`.

---

## 4. Ma trận Sở hữu Tệp Bất giao (Strict Disjoint-File Matrix & Size Audit)

> **Kết quả Kiểm toán Toán học Giao tệp (Overlap Audit)**: Trong tất cả **7 `parallel_group`** (`WAVE1-ENGINES`, `WAVE1-API-UI`, `WAVE2-ENGINES`, `WAVE2-APIS`, `WAVE2-UI`, `WAVE3-BACKEND`, `WAVE3-PARITY-UI`), tập hợp tệp của mọi cặp tác vụ trong cùng nhóm có giao bằng **$\emptyset$ (`0` xung đột)**. Mọi tác vụ có **$\le 5$ tệp mã nguồn** (`0` tác vụ `L`/`XL`).

| Task ID | Wave / Group | Quy mô (Src / Test) | Tệp tin Sở hữu (Strictly Disjoint trong mỗi Group) | Phụ thuộc (`depends_on`) |
| :--- | :--- | :---: | :--- | :--- |
| **`TASK-V31-01`** | `W1 / SEQ-DB` | `M` (`4 / 1`) | • `src/projectbrain/migrations/014_doc_versioning_v2_and_stakeholders.sql` [NEW]<br>• `src/projectbrain/core/db.py` [MOD]<br>• `src/projectbrain/core/tenant_manager.py` [MOD]<br>• `pyproject.toml` [MOD]<br>• `tests/test_migration_014_multidb.py` [NEW] | `None` |
| **`TASK-V31-02`** | `W1 / SEQ-CTR` | `M` (`3 / 1`) | • `src/projectbrain/graphify_engine/v31_contracts.py` [NEW]<br>• `src/projectbrain/plugins/base.py` [MOD]<br>• `src/projectbrain/server/security_guards.py` [NEW]<br>• `tests/test_v31_contracts_and_guards.py` [NEW] | `T01` |
| **`TASK-V31-03`** | `W1 / WAVE1-ENGINES` | `M` (`1 / 1`) | • `src/projectbrain/graphify_engine/doc_versioning.py` [MOD]<br>• `tests/test_doc_versioning_v2.py` [NEW] | `T02` |
| **`TASK-V31-04`** | `W1 / WAVE1-ENGINES` | `M` (`1 / 1`) | • `src/projectbrain/graphify_engine/doc_governance.py` [NEW]<br>• `tests/test_doc_governance.py` [NEW] | `T02` |
| **`TASK-V31-05`** | `W1 / WAVE1-ENGINES` | `M` (`3 / 1`) | • `src/projectbrain/graphify_engine/store.py` [MOD]<br>• `src/projectbrain/graphify_engine/kb_linker.py` [MOD]<br>• `src/projectbrain/graphify_engine/doc_synthesizer.py` [MOD]<br>• `tests/test_branch_doc_promotion.py` [NEW] | `T02` |
| **`TASK-V31-06`** | `W1 / SEQ-SEC-IAM` | `M` (`2 / 1`) | • `src/projectbrain/server/api.py` [MOD]<br>• `src/projectbrain/server/routes/auth.py` [MOD]<br>• `tests/test_security_iam_v31.py` [NEW] | `CP-1` (`T03..T05`) |
| **`TASK-V31-07`** | `W1 / WAVE1-API-UI` | `M` (`3 / 1`) | • `src/projectbrain/server/routes/sources.py` [MOD]<br>• `src/projectbrain/server/routes/docs_governance.py` [NEW]<br>• `src/projectbrain/server/routes/graphify.py` [MOD]<br>• `tests/test_dms_routes.py` [NEW] | `T06` |
| **`TASK-V31-08`** | `W1 / WAVE1-API-UI` | `M` (`5 / 0`) | • `src/projectbrain/server/static/vendor/dompurify.min.js` [NEW]<br>• `src/projectbrain/server/static/modules/workbench_bridge.js` [NEW]<br>• `src/projectbrain/server/static/modules/persona_nav.js` [NEW]<br>• `src/projectbrain/server/static/index.html` [MOD]<br>• `src/projectbrain/server/static/app.js` [MOD] | `T06` |
| **`TASK-V31-09`** | `W1 / SEQ-DOCHUB` | `M` (`3 / 0`) | • `src/projectbrain/server/static/modules/doc_hub.js` [NEW]<br>• `src/projectbrain/server/static/modules/doc_diff_viewer.js` [NEW]<br>• `src/projectbrain/server/static/style.css` [MOD] | `T07`, `T08` |
| **`TASK-V31-10`** | `W2 / WAVE2-ENGINES` | `M` (`1 / 1`) | • `src/projectbrain/graphify_engine/ba_rtm.py` [NEW]<br>• `tests/test_ba_rtm.py` [NEW] | `CP-2` |
| **`TASK-V31-11`** | `W2 / WAVE2-ENGINES` | `M` (`3 / 1`) | • `src/projectbrain/graphify_engine/qc_uat.py` [NEW]<br>• `src/projectbrain/plugins/builtins/brain_consumer_plugins.py` [MOD]<br>• `src/projectbrain/plugins/builtins/etl_and_flow_plugins.py` [MOD]<br>• `tests/test_qc_uat.py` [NEW] | `CP-2` |
| **`TASK-V31-12`** | `W2 / WAVE2-ENGINES` | `M` (`2 / 1`) | • `src/projectbrain/graphify_engine/learning_engine.py` [NEW]<br>• `src/projectbrain/memory/hsg.py` [MOD]<br>• `tests/test_learning_engine.py` [NEW] | `CP-2` |
| **`TASK-V31-13`** | `W2 / WAVE2-ENGINES` | `M` (`3 / 1`) | • `src/projectbrain/plugins/builtins/tracker_bridges.py` [NEW]<br>• `src/projectbrain/plugins/builtins/__init__.py` [MOD]<br>• `src/projectbrain/server/routes/plugins_v3.py` [MOD]<br>• `tests/test_tracker_bridges.py` [NEW] | `CP-2` |
| **`TASK-V31-14`** | `W2 / WAVE2-APIS` | `S` (`1 / 1`) | • `src/projectbrain/server/routes/ba.py` [NEW]<br>• `tests/test_ba_routes.py` [NEW] | `CP-3` (`T10`) |
| **`TASK-V31-15`** | `W2 / WAVE2-APIS` | `S` (`1 / 1`) | • `src/projectbrain/server/routes/qa_uat.py` [NEW]<br>• `tests/test_qa_uat_routes.py` [NEW] | `CP-3` (`T11`, `T13`) |
| **`TASK-V31-16`** | `W2 / WAVE2-APIS` | `M` (`2 / 1`) | • `src/projectbrain/server/routes/learning.py` [NEW]<br>• `src/projectbrain/ai/runtime_settings.py` [MOD]<br>• `tests/test_learning_routes.py` [NEW] | `CP-3` (`T12`) |
| **`TASK-V31-17`** | `W2 / WAVE2-UI` | `M` (`3 / 0`) | • `src/projectbrain/server/static/modules/ba_workspace.js` [NEW]<br>• `src/projectbrain/server/static/modules/ba_rtm.js` [NEW]<br>• `src/projectbrain/server/static/modules/spec_studio.js` [NEW] | `T08`, `T14` |
| **`TASK-V31-18`** | `W2 / WAVE2-UI` | `M` (`3 / 0`) | • `src/projectbrain/server/static/modules/qc_workbench.js` [NEW]<br>• `src/projectbrain/server/static/modules/qc_uat.js` [NEW]<br>• `src/projectbrain/server/static/modules/qc_rca.js` [NEW] | `T08`, `T15` |
| **`TASK-V31-19`** | `W2 / WAVE2-UI` | `S` (`2 / 0`) | • `src/projectbrain/server/static/modules/learning_hub.js` [NEW]<br>• `src/projectbrain/server/static/modules/feedback_widget.js` [NEW] | `T08`, `T16` |
| **`TASK-V31-20`** | `W3 / WAVE3-BACKEND` | `M` (`3 / 1`) | • `src/projectbrain/graphify_engine/pm_release.py` [NEW]<br>• `src/projectbrain/server/routes/pm.py` [MOD]<br>• `src/projectbrain/server/routes/kb.py` [MOD]<br>• `tests/test_pm_release.py` [NEW] | `CP-4` |
| **`TASK-V31-21`** | `W3 / WAVE3-BACKEND` | `M` (`3 / 1`) | • `src/projectbrain/server/routes/portal.py` [NEW]<br>• `src/projectbrain/server/routes/master_topology.py` [MOD]<br>• `src/projectbrain/graphify_engine/hub_bootstrap.py` [MOD]<br>• `tests/test_portal_routes.py` [NEW] | `CP-4` |
| **`TASK-V31-22`** | `W3 / WAVE3-PARITY-UI` | `M` (`2 / 1`) | • `src/projectbrain/ai/mcp.py` [MOD]<br>• `src/projectbrain/main.py` [MOD]<br>• `tests/test_mcp_cli_v31.py` [NEW] | `T20`, `T21` |
| **`TASK-V31-23`** | `W3 / WAVE3-PARITY-UI` | `M` (`5 / 0`) | • `src/projectbrain/server/static/modules/pm_release_hub.js` [NEW]<br>• `src/projectbrain/server/static/modules/client_portal.js` [NEW]<br>• `src/projectbrain/server/static/modules/i18n.js` [NEW]<br>• `src/projectbrain/server/static/index.html` [MOD]<br>• `src/projectbrain/server/static/app.js` [MOD] | `T20`, `T21` |
| **`TASK-V31-24`** | `W3 / SEQ-VERIFY` | `M` (`0 / 2`) | • `tests/test_security_dms_v2.py` [NEW]<br>• `tests/test_e2e_v31_suite.py` [NEW] | `T22`, `T23` |

> **Ghi chú đối chiếu tên tệp với Spec Mục 6.3**:
> - `server/security_guards.py` thực thi các tiện ích bảo mật `security.py` của Spec 6.3 (tách khỏi `core/` để tránh import vòng với FastAPI `HTTPException`/`Request`).
> - `graphify_engine/learning_engine.py` thực thi module `ai_learning.py` của Spec 6.3.
> - `plugins/builtins/brain_consumer_plugins.py` là tệp thực tế hiện có trong repo chứa `RCATriageMemoryPlugin` (`brain.rca`) và `OracleKnowledgeJudgePlugin` (`brain.oracle`) (không tạo trùng `brain_rca.py`).

---

## 5. Chi tiết Kỹ thuật từng Tác vụ (`TASK-V31-01` .. `TASK-V31-24`) & Cột mốc (`CP-1` .. `CP-5`)

### Wave 1 — Enterprise DMS v2 Core, Governance & Document Hub UI (`M1`, `M2`, `M3`)

#### `TASK-V31-01` — DB Schema `014` & Multi-Tenant Foundation (`SEQ-DB`)
- **Phạm vi**:
  1. Tạo `src/projectbrain/migrations/014_doc_versioning_v2_and_stakeholders.sql` theo đúng toàn văn ANSI SQLite/PG DDL trong Spec Mục 4.2.C (3 bảng Master + 15 bảng Project-Root + 2 index hiệu năng trên tenant tables).
  2. Cập nhật `src/projectbrain/core/db.py`:
     - Nâng cấp `translate_query()` thành quote-aware (`_find_placeholders()`) để dấu `?` nằm trong chuỗi literal không bị đổi sang `%s`.
     - Thêm `account_persona_profiles`, `document_templates`, `project_governance_policies` vào `_MASTER_ONLY_TABLES`.
     - Thêm toàn bộ 15 bảng project-root mới + `v3_rca_incidents` vào `_PROJECT_ROOT_TABLES`; **gỡ `v3_rca_incidents` khỏi `_PROJECT_NO_BRANCH_TABLES`**; đảm bảo `fanout` bỏ qua non-root schemas cho `_PROJECT_ROOT_TABLES`.
  3. Cập nhật `src/projectbrain/core/tenant_manager.py`:
     - Cập nhật `_TENANT_COMMON_STATEMENTS`: `document_versions` với đầy đủ cột v2 + `UNIQUE(project_id, source_id, branch, doc_key, version)` + 2 index; **gỡ `v3_rca_incidents` khỏi `_TENANT_COMMON_STATEMENTS`**.
     - Cập nhật `_ROOT_ONLY_STATEMENTS`: thêm 15 bảng project-root mới + `v3_rca_incidents` hợp nhất (gồm cột `severity`, `status`, `resolved_at`, `uat_execution_id`).
     - Thêm `_ensure_doc_v2_columns_on_conn(conn, is_pg)` (append 18 cột v2 cho `document_versions` + 2 cột `resolution_mode`/`baseline_tag` cho `master_shared_doc_bindings` + rebuild/upgrade `UNIQUE` constraint có `source_id`) và `_ensure_v2_project_root_tables_on_conn(conn, is_pg)` (idempotent cho `pb_proj_*` cũ từ v3.0).
     - Sửa `_create_pg_views_for_branch()`: đặt cột mới **SAU** `resolved_tier` (hoặc `DROP VIEW IF EXISTS` trước khi tạo lại) và thêm `AND b.source_id = r.source_id` trong `NOT EXISTS`.
     - Trích xuất `analyze_cross_source_impact(project_id, target, source_id=None, branch="main", relation_depth=2)` từ logic inline của `ai/mcp.py` sang `tenant_manager.py`.
  4. Cập nhật `pyproject.toml`: thêm dependency `defusedxml>=0.7.1`.
- **Kiểm chứng (`tests/test_migration_014_multidb.py`)**:
  `pytest tests/test_migration_014_multidb.py tests/test_multi_db_and_branch_schema.py tests/test_project_sources_isolation.py -v`

#### `TASK-V31-02` — Shared Protocols & Security Guards (`SEQ-CTR`)
- **Phạm vi**:
  1. Tạo `src/projectbrain/graphify_engine/v31_contracts.py`: định nghĩa `AuditHook`, `LearnedRulesProvider`, `UATStatusProvider` ABCs + lightweight registry (`register_audit_hook`/`get_audit_hook`, `register_learned_rules_provider`/`get_learned_rules_provider`, `register_uat_status_provider`/`get_uat_status_provider`) với no-op fallback an toàn để module tách biệt test độc lập.
  2. Cập nhật `src/projectbrain/plugins/base.py`: thêm `PluginCategory.TRACKER_BRIDGE` và `TrackerBridgePlugin(BasePlugin)`.
  3. Tạo `src/projectbrain/server/security_guards.py`: đầy đủ các hàm bảo vệ tại Mục 3.3 (`validate_doc_key`, `validate_doc_version`, magic-byte/ZIP-bomb/`defusedxml` XML loader, per-project path jail, `_validate_outbound_url` SSRF guard, HMAC-SHA256 + 300s replay + nonce cache, secret encrypt/decrypt, `sanitize_spreadsheet_cell`, `SlidingWindowRateLimiter`).
- **Kiểm chứng (`tests/test_v31_contracts_and_guards.py`)**:
  `pytest tests/test_v31_contracts_and_guards.py tests/test_plugin_kernel.py -v`

#### `TASK-V31-03` — M1 Core Engine (`WAVE1-ENGINES`)
- **Phạm vi (`src/projectbrain/graphify_engine/doc_versioning.py`)**:
  - Thay `INSERT OR REPLACE` bằng ANSI `INSERT INTO ... ON CONFLICT (project_id, source_id, branch, doc_key, version) DO UPDATE SET ...`.
  - Lọc cứng `source_id` trong `list_documents`, `list_document_versions`, `diff_document_versions` và luôn tính lại `unit_sha256` ở phía server.
  - Cài đặt khóa đồng thời theo `(project_id, source_id, branch, doc_key)`, version immutability (`409 Conflict` khi trùng `doc_version` tường minh), optimistic lock (`expected_parent_version`, `expected_state`).
  - Cài đặt `get_document_content(unit_offset, unit_limit, format)` và `prepare_document_download(format=original|md|docx|pdf, include_cover=True)` (DOCX cover page + revision table chạy trong `asyncio.to_thread()`, lưu blob cục bộ qua path jail `.projectbrain/doc_blobs/<sanitized_project_id>/`, kiểm tra `PB_MAX_PROJECT_BLOB_MB`).
  - Nâng cấp `diff_document_versions`: metadata-only khi `include_content=false`, `from_markdown`/`to_markdown`/`unified_diff` (offload `difflib` qua `asyncio.to_thread()`), hỗ trợ chéo `from_branch`/`to_branch` & `from_source_id`/`to_source_id`, pagination `unit_offset`/`unit_limit`, `ai_semantic_summary` + `provider_used`/`fallback_reason`.
  - Cài đặt `rollback_document_version` (non-destructive `vK -> vN+1`, duyệt branch lineage, **0 OCR**, smart vector reuse qua `clone_memory_with_vectors()`, tôn trọng `require_doc_approval` / `activate=False`, ghi `AuditHook`).
  - Cài đặt `patch_document_metadata` (reset `approval_status='draft'` khi chuyển sang governed scope/role), `archive_or_deprecate_document` (xóa active vectors & graph nodes, trả `409` nếu bị ghim baseline `frozen`/`released`), `restore_document` (về `status='draft'`), `upload_batch`, `search_document_history`, phát hiện `is_translation_stale`, và hỗ trợ `master_shared_doc_bindings.resolution_mode`.
  - Cài đặt `promote_branch_documents(project_id, source_branch, target_branch, source_id=None, dry_run=False)` chạy **TRƯỚC** khi drop overlay schema + snapshot hoàn tác (`rollback_promoted_documents`) nếu graph drop thất bại + gọi `get_learned_rules_provider().handle_document_mutated(...)` khi xuất bản `vN+1`/rollback/archive.
- **Kiểm chứng**: `pytest tests/test_doc_versioning_v2.py tests/test_branch_delta_and_doc_versioning.py -v`

#### `TASK-V31-04` — M2 Governance Engine (`WAVE1-ENGINES`)
- **Phạm vi (`src/projectbrain/graphify_engine/doc_governance.py`)**:
  - Máy trạng thái chính tắc `(status, approval_status)` (Spec Mục 4.1), bảo đảm `draft`/`in_review`/`changes_requested`/`rejected`/`approved` **không bao giờ** đánh chỉ mục RAG/GraphStore cho tới `publish` (`approved -> active`).
  - Quản trị `project_governance_policies` (Master DB) với **Q1 Backward Compatibility Guard**: kiểm tra `(PB_REQUIRE_REST_AUTH | PB_REQUIRE_DOC_APPROVAL | auth_method == 'session' | explicit policy row)`.
  - `document_reviews` (cưỡng chế `prevent_self_approval=true` bằng `actor.username != doc.created_by_username`), `document_comments` (`visibility: internal | client_visible`, kiểm tra `parent_comment_id` cùng `(project_id, doc_key, version)` & cùng visibility khi `client` bình luận).
  - `document_baselines` + `document_baseline_items` + `freeze` (bất biến `409` sau freeze) + `compare_baselines(base_tag, target_tag)` (CR Delta Report).
  - `HashChainedAuditService(AuditHook)` ghi append-only `governance_audit_logs` với `entry_hash = SHA256(prev_hash || canonical_fields)` theo từng `project_id` + `verify_audit_chain(project_id) -> bool`.
  - `document_templates` (Master DB hỗ trợ `__global__`, seed sẵn 8+ mẫu chuẩn: `brd`, `srs`, `prd`, `user_story`, `gherkin_ac`, `gap_analysis`, `api_contract`, `change_request`, `release_notes`, `adr`) + `get_notifications_feed(project_id, username)`.
- **Kiểm chứng**: `pytest tests/test_doc_governance.py -v`

#### `TASK-V31-05` — Graph Promotion Hook, KB Linker & Safe Export (`WAVE1-ENGINES`)
- **Phạm vi**:
  1. `src/projectbrain/graphify_engine/store.py`: bổ sung hook/callback `pre_drop_callback` & `rollback_callback` phối hợp pre-drop document promotion & chuẩn hóa exception/correlation context khi `promote_branch_to_root` gặp lỗi để caller chạy compensating rollback sạch sẽ.
  2. `src/projectbrain/graphify_engine/kb_linker.py`: cho phép `UnifiedKBBuilder.trace_code_and_docs()` nhận `store` đã nạp sẵn (tránh load subgraph nhiều lần) và lọc `source_id`.
  3. `src/projectbrain/graphify_engine/doc_synthesizer.py`: áp dụng `sanitize_spreadsheet_cell()` từ `security_guards.py` cho mọi ô xuất `.xlsx` chống formula injection (`=`, `+`, `-`, `@`, `\t`, `\r`).
  4. **Cô lập Song song (`T05` vs `T03`)**: `tests/test_branch_doc_promotion.py` kiểm thử đơn vị hợp đồng `pre_drop_callback` & `rollback_callback` của `GraphStore` bằng **stub/mock callback** (**0 import từ `doc_versioning.py`** để `T05` chạy song song hoàn toàn với `T03` trong `WAVE1-ENGINES`); kiểm thử tích hợp thực `AC-DMS-07` giữa `promote_branch_documents()` (`T03`) và `GraphStore.promote_branch_to_root()` (`T05`) thực hiện tại `TASK-V31-07` (`tests/test_dms_routes.py`, sau `CP-1 -> T06 -> T07`).
- **Kiểm chứng**: `pytest tests/test_branch_doc_promotion.py tests/test_doc_synthesizer.py tests/test_kb_linker.py tests/test_graphify_store.py -v`

#### Checkpoint `CP-1` (Sau `TASK-V31-01..05`)
- **Điều kiện qua cửa**:
  - `pytest tests/test_migration_014_multidb.py tests/test_v31_contracts_and_guards.py tests/test_doc_versioning_v2.py tests/test_doc_governance.py tests/test_branch_doc_promotion.py -v` xanh 100%.
  - Toàn bộ **228+ baseline tests** xanh (`pytest --ignore=tests/test_live_project_kb.py -q`).

#### `TASK-V31-06` — Security & IAM Gate (`SEQ-SEC-IAM`, Channel B — `gemini-4-carbon`)
- **Phạm vi**:
  1. `src/projectbrain/server/api.py`:
     - Thu hẹp miễn trừ auth `#L832` từ `path.startswith("/docs/")` thành đúng 4 path `{"/docs", "/docs/oauth2-redirect", "/openapi.json", "/redoc"}`.
     - Thêm `"/dms"`, `"/ba"`, `"/qa"`, `"/portal"`, `"/learning"`, `"/notifications"` vào `_PROTECTED_REST_PREFIXES`.
     - Bổ sung `"/auth/me/active-persona"` vào `is_self_service_auth_route` (`#L843`).
     - Cài đặt **default-deny allowlist** cho capability `portal:only` trên cả `rest_auth_middleware` và `_McpAsgiMiddleware`: danh sách GET được duyệt (gồm `GET /learning/rules` `client_visible`, approved `/versions` & `/diff`, **chặn cứng `/kb/exports/*`**) + đúng 3 POST trong `_CLIENT_ALLOWED_WRITE_PATTERNS` (kèm rate-limit & project scope check).
     - Truyền `ContextVar` đầy đủ `(username, role, persona, capabilities, allowed_projects, auth_method, has_default_token)` vào REST & FastMCP; mở rộng `_WRITE_TOOL_KEYWORDS` thêm 16 từ khóa ghi v3.1 (`rollback`, `approve`, `publish`, `transition`, `archive`, `deprecate`, `restore`, `signoff`, `baseline`, `freeze`, `comment`, `patch`, `waive`, `feedback`, `learn`, `revoke`).
     - Thêm Security Headers (`Content-Security-Policy`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`), cấu hình `PB_CORS_ORIGINS` tường minh, tin `X-Forwarded-For` chỉ khi thuộc `PB_TRUSTED_PROXIES`, làm sạch HTTP 500 kèm `correlation_id`, và `_include_optional_v31_routers(app)` nạp động `docs_governance`, `ba`, `qa_uat`, `learning`, `portal`.
  2. `src/projectbrain/server/routes/auth.py`:
     - Cookie session `HttpOnly; SameSite=Lax` khi `/auth/login`, đọc session cookie trong `get_authenticated_account()`.
     - **Q4 Default Mapping**: tài khoản `role == "reader"` không có dòng trong `account_persona_profiles` mặc định ánh xạ thành `primary_persona="client"`, `capabilities=["portal:only", "doc:read_approved", "doc:comment", "learning:submit_feedback", "uat:client_signoff", "export:download"]`.
     - Endpoint `PUT /auth/personas/{username}` (admin-only), `POST /auth/me/active-persona` (chỉ chuyển trong `allowed_personas_json`), cascade-delete `account_persona_profiles` khi `DELETE /auth/accounts/{username}`, cờ `has_default_token`, và helper `_require_capability(request, min_role, capability, project_id, disallow_seed_token=False)` kiểm tra `effective_role >= min_role AND capability in effective_capabilities` (tôn trọng `role_scope` của `pb_pat_*`) + ghi `governance_audit_logs` khi từ chối `403`.
- **Kiểm chứng**: `pytest tests/test_security_iam_v31.py tests/test_full_auth_system.py tests/test_mcp_auth.py -v`

#### `TASK-V31-07` — DMS & Governance REST Routes (`WAVE1-API-UI`, chạy song song `T08` sau `T06`)
- **Phạm vi**:
  1. `src/projectbrain/server/routes/sources.py`: sửa `parse_tenant_spec`/`source_id` trên `/documents`, `/versions`, `/diff`; bổ sung `/content` (phân trang), `/download` (header `attachment` + `nosniff` + `CSP: sandbox`), `/rollback`, `/upload-batch` (multi-file/ZIP + ZIP-bomb check), `/search-history`, `PATCH /sources/documents/{doc_key}`, `DELETE /sources/documents/{doc_key}`, `POST /sources/documents/{doc_key}/restore`. Lọc cứng approved-only cho `portal:only`.
  2. `src/projectbrain/server/routes/docs_governance.py` [NEW]: `POST /sources/documents/{doc_key}/versions/{version}/transition`, `GET/POST/PATCH .../comments`, `GET /sources/documents/{doc_key}/audit`, `GET/POST /dms/baselines`, `POST /dms/baselines/{release_tag}/freeze`, `GET /dms/baselines/compare`, `GET/POST/PUT /dms/templates`, `GET/PUT /dms/governance-policy`, `GET /notifications/feed`.
  3. `src/projectbrain/server/routes/graphify.py`: mở rộng `PromoteRequest` với `source_id`, `include_documents=True`, `dry_run=False`; chạy `promote_branch_documents()` (`T03`) **TRƯỚC** `promote_branch_to_root()` (`T05`) kèm compensating rollback khi lỗi — xác minh tích hợp thực toàn vẹn `AC-DMS-07` trong `tests/test_dms_routes.py`.
- **Kiểm chứng**: `pytest tests/test_dms_routes.py tests/test_graphify_integration.py -v`

#### `TASK-V31-08` — SPA ES Module Bridge & Session Hardening (`WAVE1-API-UI`, chạy song song `T07` sau `T06`)
- **Phạm vi**:
  1. Vendor `src/projectbrain/server/static/vendor/dompurify.min.js`.
  2. Tạo `src/projectbrain/server/static/modules/workbench_bridge.js`: xuất `window.PBWorkbench` (`apiFetch` dùng `credentials: 'same-origin'` không còn `?token=`/`localStorage` token dài hạn, `getContext`/`subscribeContext`, `getAccount`/`hasCapability`, `showToast`, `confirmAction`, `escapeHTML`, `renderSafeMarkdown` dùng DOMPurify chặn `<script>` & `javascript:`/`data:` URLs, `registerRoutes`).
  3. Tạo `src/projectbrain/server/static/modules/persona_nav.js`: Persona Switcher (gọi `POST /auth/me/active-persona`, chỉ hiện persona trong `allowed_personas_json`), ẩn menu nội bộ khi `portal:only`, chuông thông báo gọi `GET /notifications/feed`.
  4. Cập nhật `src/projectbrain/server/static/index.html` & `app.js`: chuyển sang `<script type="module" src="/static/app.js">`, nạp `dompurify.min.js`, nối `registerRoutes` vào `normalizePathname()`, bỏ lưu token vào `localStorage`, gắn khung tab Document Hub (`/app/docs`).
- **Kiểm chứng**: `node --check src/projectbrain/server/static/modules/workbench_bridge.js src/projectbrain/server/static/modules/persona_nav.js` + `pytest tests/test_security_iam_v31.py -v`

#### `TASK-V31-09` — M3 Document Hub & Diff Viewer UI (`SEQ-DOCHUB`)
- **Phạm vi**:
  1. `src/projectbrain/server/static/modules/doc_hub.js` [NEW]: giao diện `/app/docs` + `/app/docs?view=approvals` (Tech Lead Approval Queue với `supersedes_doc_keys`), cây thư mục `scope`/`doc_role`/`source_id`, bảng phiên bản + thùng rác Archived/Restore, Markdown reader dùng `renderSafeMarkdown()`, Upload New Version prefill (`doc_key`/`base_version`/`change_summary`), Upload Batch, Pinning Selector (`resolution_mode`), hộp thoại Approve/Rollback/Comment (`internal` vs `client_visible`)/Baseline + nút tải trực tiếp.
  2. `src/projectbrain/server/static/modules/doc_diff_viewer.js` [NEW]: side-by-side & unified Diff Viewer chọn chéo branch/source + banner `provider_used`/`fallback_reason` cho AI Semantic Diff.
  3. `src/projectbrain/server/static/style.css` [MOD]: kiểu dáng Enterprise DMS, Diff Viewer, Persona Switcher, Badges trạng thái & Approval Queue.
- **Kiểm chứng**: `node --check src/projectbrain/server/static/modules/doc_hub.js src/projectbrain/server/static/modules/doc_diff_viewer.js` + smoke check HTTP `/app/docs` trả 200.

#### Checkpoint `CP-2` (Wave 1 Sign-Off — Sau `TASK-V31-06..09`)
- **Điều kiện qua cửa**: Toàn bộ test Wave 1 xanh (`AC-DMS-01..09`, `AC-SEC-01..06` nền tảng) + **228+ baseline tests** xanh 100%.

---

### Wave 2 — BA/RTM, QC/UAT & M8 AI Self-Learning (`M4`, `M5`, `M8`)

#### `TASK-V31-10` — M4 BA Requirements, Re-anchor & Impact Engine (`WAVE2-ENGINES`)
- **Phạm vi (`src/projectbrain/graphify_engine/ba_rtm.py`)**:
  - CRUD `requirements` + `requirement_revisions` + `requirement_links` (bắt buộc `project_id`, hỗ trợ `branch`), `extract_requirements_from_doc` nhận diện Gherkin EN/VI/JA (`Given/When/Then`, `Cho/Khi/Thì`, `前提/もし/ならば`).
  - `reanchor_requirement`: khi tài liệu lên `v2`, đối chiếu `unit_sha256` / `unit_index`, tạo revision mới và **bảo toàn 100% `requirement_links`**.
  - `analyze_document_version_impact`: gọi `diff_document_versions(..., include_content=True)` + **Structural OpenAPI Breaking-Change Detector** (xóa endpoint, thêm required param, đổi kiểu schema) + nạp `store.get_resolved_subgraph()` **đúng 1 lần** truyền vào `trace_code_and_docs(store=..., source_id=...)` + gọi `tenant_manager.analyze_cross_source_impact()` + `brain.planner` Test DAG.
  - `build_rtm(project_id, branch, filter)` tích hợp tùy chọn `get_uat_status_provider()` phân loại `Covered`/`Orphan`/`Untested`/`Drifted`/`Unapproved` + `export_rtm_xlsx()` dùng `openpyxl` (>= 2 sheets: *RTM Matrix*, *Summary & Coverage*) với `sanitize_spreadsheet_cell()`.
- **Kiểm chứng**: `pytest tests/test_ba_rtm.py -v`

#### `TASK-V31-11` — M5 QC/UAT Engine & RCA/Oracle Hardening (`WAVE2-ENGINES`)
- **Phạm vi**:
  1. `src/projectbrain/graphify_engine/qc_uat.py` [NEW]: quản lý `uat_cycles` (cả QC `signoff_*` lẫn Client `client_signoff_*` độc lập) + `uat_executions` (`priority`, `retest_count`, `retest_ready`, `fix_commit_sha`), `clone_uat_cycle(mode=retest_failed_and_impacted|carry_passed|full)` tăng `retest_count` & nối `parent_cycle_id`, triển khai `UATStatusProvider` đăng ký vào `v31_contracts`, và `suggest_testcases_from_diff()` (LLM + **Zero-Key Deterministic Heuristic Fallback** EN/VI/JA trả rõ `provider_used` & `fallback_reason`).
  2. `src/projectbrain/plugins/builtins/brain_consumer_plugins.py` [MOD]:
     - Hợp nhất `RCATriageMemoryPlugin` (`brain.rca`) lên `core.db.db` (`_PROJECT_ROOT_TABLES`), hỗ trợ `severity`, `status`, `resolved_at`, `uat_execution_id` và cập nhật trạng thái triage.
     - Trong `OracleKnowledgeJudgePlugin` (`brain.oracle`): chỉ dùng `get_learned_rules_provider()` cho phần `explanation` và gợi ý khắc phục **SAU** khi các luật tất định (`ErrorCodeRule`, `HardFault`, HTTP 5xx, power budget) đã ra phán quyết — tuyệt đối không ghi đè verdict tất định.
  3. `src/projectbrain/plugins/builtins/etl_and_flow_plugins.py` [MOD]: chuyển toàn bộ phân tích XML (TestRail XML, Qt `.ui`) sang `defusedxml.ElementTree` chống XXE.
- **Kiểm chứng**: `pytest tests/test_qc_uat.py tests/test_brain_consumer_plugins.py tests/test_etl_and_flow_plugins.py -v`

#### `TASK-V31-12` — M8 AI Self-Learning Engine & HSG Quarantine (`WAVE2-ENGINES`)
- **Phạm vi**:
  1. `src/projectbrain/memory/hsg.py` [MOD]: bổ sung tham số `salience: Optional[float] = None` và `skip_simhash_dedup: bool = False` vào `add_hsg_memory` (để quy tắc `M8` dùng `salience=0.95` & không đụng `memory_id` chunk tài liệu); lọc cứng metadata quy tắc `M8` (`rule_status == 'active'`, `visibility`, `scope_type`, `target_doc_key`, `target_persona`, `branch`) ngay trong `hsg_query()` / `_memory_matches_source_target()`.
  2. `src/projectbrain/graphify_engine/learning_engine.py` [NEW]:
     - Ghi nhận `ai_feedback_records` (khóa cứng `submitted_by_*` từ auth context; `from_comment` kế thừa nguyên vẹn `document_comments.visibility`; `client` bị strip `requirement_id`/`source_memory_ids` & ép `visibility='client_visible'`).
     - Phê duyệt bắt buộc (`review_feedback`): chặn self-approval & `client`; hỗ trợ `dry_run=true` phát hiện xung đột (cosine > `0.82` hoặc trùng từ khóa trên cùng `target_doc_key`) trả `conflicts[]`; hỗ trợ hạ `visibility` xuống `internal`; cấp mã `LR-001` an toàn đồng thời (lock theo `project_id` + retry `IntegrityError`) và **commit `learned_knowledge_rules` TRƯỚC khi ghi HSG `reflective`**; bounded salience decay cho `source_memory_ids`; tự động comment + cảnh báo khi `feedback_type == 'outdated_doc'`.
     - Triển khai `LearnedRulesProvider` (`retrieve_matching_rules` hybrid vector + keyword offline/zero-key, lọc cứng theo `visibility_filter`, `format_nonce_prompt_block` sinh thẻ ngẫu nhiên `<pb_learned_rules_{nonce}>`, và `handle_document_mutated` tự chuyển `needs_revalidation` khi `target_unit_sha256` thay đổi).
     - `rate_learned_rule`: lưu phiếu duy nhất vào `learned_rule_votes` (`UNIQUE(project_id, rule_id, actor_username)`), chỉ auto-revalidate khi `COUNT(DISTINCT actor_username) >= 2` và đạt ngưỡng tỷ lệ lỗi.
     - **Full 3-Step HSG Purge** cho cả `revoke`, `needs_revalidation`, `supersede`: (1) `store.deleteVectors(mid)`, (2) `q.del_mem(mid)`, (3) `invalidate_source_query_cache(project_id)` + ghi `AuditHook`.
     - `query_attribution_matrix(project_id, doc_key, req_code, rule_code, username, format=json|csv|xlsx)` có chống formula injection.
- **Kiểm chứng**: `pytest tests/test_learning_engine.py -v`

#### `TASK-V31-13` — Pluggable Tracker Bridges & Webhook Sync-Back (`WAVE2-ENGINES`)
- **Phạm vi**:
  1. `src/projectbrain/plugins/builtins/tracker_bridges.py` [NEW]: 5 adapters kế thừa `TrackerBridgePlugin` (`tracker.openproject`, `tracker.jira`, `tracker.linear`, `tracker.github_issues`, `tracker.gitlab_issues`) dùng `httpx` + `_validate_outbound_url()` (`follow_redirects=False`) + `encrypt_secret`/`decrypt_secret` + `verify_hmac_webhook` (300s window + nonce). Khi webhook báo ticket đã resolve/closed, cập nhật `uat_executions.status = 'retest_ready'` + `fix_commit_sha` + ghi `AuditHook`.
  2. `src/projectbrain/plugins/builtins/__init__.py` [MOD]: đăng ký 5 tracker bridge plugins vào `get_all_builtin_plugins()`.
  3. `src/projectbrain/server/routes/plugins_v3.py` [MOD]: mở rộng `_redact_plugin_config()` che toàn bộ secret/token/webhook_secret của tracker; ràng buộc `brain.rca` dùng `core.db.db` trong chế độ SQLite multi-DB; gắn route `POST /v3/webhooks/tracker/{tracker_id}` + `POST /v3/trackers/{tracker_id}/push`.
- **Kiểm chứng**: `pytest tests/test_tracker_bridges.py tests/test_v3_plugin_integration.py -v`

#### Checkpoint `CP-3` (Sau `TASK-V31-10..13`)
- **Điều kiện qua cửa**: `pytest tests/test_ba_rtm.py tests/test_qc_uat.py tests/test_learning_engine.py tests/test_tracker_bridges.py -v` xanh 100%.

#### `TASK-V31-14` — M4 BA REST Routes (`WAVE2-APIS`)
- **Phạm vi (`src/projectbrain/server/routes/ba.py`)**: `GET/POST/PATCH/DELETE /ba/requirements`, `POST /ba/requirements/extract-from-doc`, `POST /ba/requirements/{req_id}/reanchor`, `POST /ba/requirements/{req_id}/links`, `GET /ba/rtm`, `GET /ba/rtm/export.xlsx`, `GET /sources/documents/{doc_key}/impact` (chặn `portal:only`, bắt buộc `project_id`).
- **Kiểm chứng**: `pytest tests/test_ba_routes.py -v`

#### `TASK-V31-15` — M5 QC/UAT & RCA REST Routes (`WAVE2-APIS`)
- **Phạm vi (`src/projectbrain/server/routes/qa_uat.py`)**: `GET/POST /qa/uat/cycles`, `POST /qa/uat/cycles/{cycle_id}/clone`, `GET/POST /qa/uat/cycles/{cycle_id}/executions`, `PATCH /qa/uat/executions/{exec_id}`, `POST /qa/uat/cycles/{cycle_id}/signoff`, `POST /qa/suggest-testcases-from-diff`, `GET/PATCH /qa/rca/incidents`, `POST /qa/rca/incidents/{incident_id}/push-ticket`.
- **Kiểm chứng**: `pytest tests/test_qa_uat_routes.py -v`

#### `TASK-V31-16` — M8 Learning Routes & AI Prompt Injection (`WAVE2-APIS`)
- **Phạm vi**:
  1. `src/projectbrain/server/routes/learning.py` [NEW]: `POST /learning/feedback`, `POST /learning/feedback/from-comment`, `GET /learning/feedback`, `POST /learning/feedback/{id}/review`, `GET /learning/rules`, `POST /learning/rules/{id}/rate` (chặn `portal:only`), `POST /learning/rules/{id}/revoke` (bắt buộc `project_id`), `GET /learning/attribution` (JSON/CSV/XLSX).
  2. `src/projectbrain/ai/runtime_settings.py` [MOD]: cập nhật chữ ký `run_rag_chat` & `run_pm_doc_generation` mang đầy đủ `(project_id, persona, visibility_filter)`; tiêm `<pb_learned_rules_{nonce}>` phi-chỉ-lệnh + trả `applied_learned_rules[]`; bọc nội dung tài liệu bằng `<pb_doc_nonce_...>`; gỡ ảnh URL ngoài (`![](http...)`) khỏi Markdown do Copilot sinh; mở rộng `sanitize_secret()` che thêm prefix token tracker (`ghp_`, `glpat-`, `lin_api_`, `ATATT3`).
- **Kiểm chứng**: `pytest tests/test_learning_routes.py tests/test_ai_provider_settings.py -v`

#### `TASK-V31-17` — M4 BA Workspace, RTM & Spec Studio UI (`WAVE2-UI`)
- **Phạm vi**:
  - `src/projectbrain/server/static/modules/ba_workspace.js` [NEW]: `/app/ba/requirements` (CRUD, Extract EN/VI/JA, Re-anchor Banner khi tài liệu lên `v2`, Pre-Approval Impact Drawer gọi `/sources/documents/{doc_key}/impact`).
  - `src/projectbrain/server/static/modules/ba_rtm.js` [NEW]: `/app/ba/rtm` (bảng RTM lọc `all|orphan|untested|drifted|unapproved`, nút tải `.xlsx`).
  - `src/projectbrain/server/static/modules/spec_studio.js` [NEW]: `/app/copilot` (chọn 8+ mẫu từ `/dms/templates`, bật `save_as_doc`, xem preview DOMPurify).
- **Kiểm chứng**: `node --check src/projectbrain/server/static/modules/ba_workspace.js src/projectbrain/server/static/modules/ba_rtm.js src/projectbrain/server/static/modules/spec_studio.js`

#### `TASK-V31-18` — M5 QC Workbench, UAT & RCA Board UI (`WAVE2-UI`)
- **Phạm vi**:
  - `src/projectbrain/server/static/modules/qc_workbench.js` [NEW]: `/app/qa/workbench` (ETL Importer kéo-thả, Vis.js Flow Graph dùng **DOM-node tooltip `document.createElement`** chống XSS, AI Oracle Judge bảng Assertion + banner `provider_used`/`fallback_reason`, Test DAG & Script Cache Inspector, Diff-to-Testcase tab).
  - `src/projectbrain/server/static/modules/qc_uat.js` [NEW]: `/app/qa/uat` (Cycles, Clone Regression Loop, Executions `P0..P3` & `retest_ready`, QC Sign-off).
  - `src/projectbrain/server/static/modules/qc_rca.js` [NEW]: `/app/qa/rca` (RCA Triage Board nhóm theo `status`/`severity`, liên kết UAT execution, nút 1-click đẩy Tracker).
- **Kiểm chứng**: `node --check src/projectbrain/server/static/modules/qc_workbench.js src/projectbrain/server/static/modules/qc_uat.js src/projectbrain/server/static/modules/qc_rca.js`

#### `TASK-V31-19` — M8 Learning Hub & Inline Feedback Widget UI (`WAVE2-UI`)
- **Phạm vi**:
  - `src/projectbrain/server/static/modules/learning_hub.js` [NEW]: `/app/learning` với 3 sub-tab (*Review Queue* kèm conflict preview `dry_run`, *Learned Rules Registry* kèm nút Revoke, *Accountability & Attribution Ledger* kèm nút xuất CSV/XLSX).
  - `src/projectbrain/server/static/modules/feedback_widget.js` [NEW]: widget nội tuyến tái sử dụng hiển thị clickable **Attribution Badges** (`[LR-xxx · Góp ý · Duyệt · Chịu trách nhiệm]`) + nút `👍` / `👎 Báo sai & Dạy lại AI` (**tự động ẩn `👍` / `/rate` khi `hasCapability('portal:only')`**, chỉ giữ `👎 Góp ý`).
- **Kiểm chứng**: `node --check src/projectbrain/server/static/modules/learning_hub.js src/projectbrain/server/static/modules/feedback_widget.js`

#### Checkpoint `CP-4` (Wave 2 Sign-Off — Sau `TASK-V31-14..19`)
- **Điều kiện qua cửa**: Toàn bộ test Wave 2 xanh (`AC-BA-01..04`, `AC-QC-01..04`, `AC-LEARN-01..05`) + không phá vỡ Wave 1 & baseline.

---

### Wave 3 — PM Release Intelligence, Client Portal, MCP/CLI Parity & Final Gate (`M6`, `M7`)

#### `TASK-V31-20` — M6 PM Release Hub & Jailed KB Exports (`WAVE3-BACKEND`)
- **Phạm vi**:
  1. `src/projectbrain/graphify_engine/pm_release.py` [NEW]:
     - `compute_release_readiness`: trọng số cấu hình (25/20/20/15/10/10), phân tầng `P0..P3`, `blocked_pct`, song song QC Sign-off & Client UAT Sign-off (qua `UATStatusProvider`), `trend_delta` với `previous_release_tag`, tích hợp `release_waivers` (bắt buộc ký kép `co_approved_by` khác tài khoản cho `severity='critical'`), ra quyết định `GO` / `GO (With N Waivers)` / `CONDITIONAL_GO` / `NO_GO`.
     - `generate_release_notes`: tổng hợp diff baseline/nhánh + verified requirements + cross-source API changes + closed RCA; sinh đồng thời bản kỹ thuật và **`client_summary`** (cưỡng chế `visibility_filter='client_visible'` bất kể caller là `pm`/`admin`); hỗ trợ lưu phiên bản `doc_role='release_notes'`.
     - `build_risk_radar`: tổng hợp `stale_docs`, `drifted_relations`, `untested_p0_reqs`, `stale_translations`, và cảnh báo `M8` (`outdated_doc` feedback + `needs_revalidation` rules) gắn `risk_owner`.
  2. `src/projectbrain/server/routes/pm.py` [MOD]: giữ tương thích ngược `PMDocRequest` (`user_id`/`project_id`, `doc_type`/`template_key`, `branch`), mở rộng 8+ loại + `save_as_doc=true`; bổ sung `GET /pm/release-readiness`, `POST /pm/release-readiness/waive`, `POST /pm/release-notes/generate`, `GET /pm/risk-radar`; truyền `(project_id, persona, visibility_filter)` khi gọi AI/RAG trong `pm_search`.
  3. `src/projectbrain/server/routes/kb.py` [MOD]: bổ sung `GET /kb/exports/list` & `GET /kb/exports/download` dùng per-project path jail `docs/kb/<sanitized_project_id>/exports/` (bị chặn với `portal:only`).
- **Kiểm chứng**: `pytest tests/test_pm_release.py tests/test_kb_routes.py -v`

#### `TASK-V31-21` — M7 Client Portal API & Conditional Q1 Auto-Seed (`WAVE3-BACKEND`)
- **Phạm vi**:
  1. `src/projectbrain/server/routes/portal.py` [NEW]:
     - `GET /portal/summary`: chỉ trả Approved Active Docs, Release Notes (`client_summary`), tiến độ UAT theo nhóm tính năng, và trạng thái Client Sign-off.
     - `POST /portal/uat/cycles/{cycle_id}/client-signoff`: bắt buộc `project_id` trong body + `WHERE id = ? AND project_id = ?`, kiểm tra `cycle_type IN ('uat','release_gate') AND status IN ('signoff_ready','signed_off')`, `len(client_signoff_notes) <= 2000`, trả **`409 Conflict`** nếu `client_signoff_status` đã ký trước đó, chỉ ghi 4 cột `client_signoff_*` + ghi `AuditHook`.
     - `GET /portal/release-pack.zip`: đóng gói động ZIP chứa Approved Specs (`.docx`/`.md`), Release Notes (`client_summary`), RTM Summary (`.xlsx` sanitized), và UAT Sign-off Certificate (chỉ lấy tài liệu `active` + `approved`/`auto_approved`).
  2. `src/projectbrain/server/routes/master_topology.py` [MOD] & `src/projectbrain/graphify_engine/hub_bootstrap.py` [MOD]: gieo dòng mặc định `project_governance_policies(require_doc_approval=1)` theo đúng **Q1 Backward Compatibility Guard** (CHỈ auto-seed khi `PB_REQUIRE_REST_AUTH=true` OR `PB_REQUIRE_DOC_APPROVAL=true` OR request có auth xác thực).
- **Kiểm chứng**: `pytest tests/test_portal_routes.py tests/test_agent_hub_bootstrap.py tests/test_project_sources_isolation.py -v`

#### `TASK-V31-22` — MCP & CLI Parity (`WAVE3-PARITY-UI`, chạy song song `T23` sau `T20`, `T21`)
- **Phạm vi**:
  1. `src/projectbrain/ai/mcp.py` [MOD]:
     - Sửa `parse_tenant_spec()` và bổ sung `source_id` + `ToolAnnotations(readOnlyHint=True)` cho `projectbrain_list_document_versions` và `projectbrain_diff_document_versions` (kèm `include_content`, `include_line_diff`).
     - Chuyển `projectbrain_cross_source_impact` gọi trực tiếp `tenant_manager.analyze_cross_source_impact()`.
     - Bổ sung đủ **9 MCP tools mới** (gắn đầy đủ `ToolAnnotations(readOnlyHint=...)` và kiểm tra `ContextVar` persona/project; gọi `pm_release.py` đã hoàn tất ở `T20`):
       `projectbrain_get_document_content`, `projectbrain_rollback_document_version`, `projectbrain_analyze_document_impact`, `projectbrain_query_rtm`, `projectbrain_get_release_readiness`, `projectbrain_get_uat_status`, `projectbrain_submit_feedback`, `projectbrain_query_learned_rules`, `projectbrain_trace_feedback_attribution`.
  2. `src/projectbrain/main.py` [MOD]: bổ sung đủ **10 lệnh CLI mới** (`list-docs`, `doc-versions`, `doc-diff`, `doc-rollback`, `doc-export`, `sync-docs`, `release-readiness`, `feedback-list`, `learning-rules`, `learning-attribution`) và đăng ký cờ vào `_CLI_VALUE_FLAGS`.
- **Kiểm chứng**: `pytest tests/test_mcp_cli_v31.py tests/test_cross_source_retrieval_mcp.py tests/test_mcp_integration.py -v`

#### `TASK-V31-23` — M6/M7 UI, i18n & Final SPA Wiring (`WAVE3-PARITY-UI`, chạy song song `T22` sau `T20`, `T21`)
- **Phạm vi**:
  1. `src/projectbrain/server/static/modules/pm_release_hub.js` [NEW]: `/app/pm/release-gate` (điểm 0–100, `P0..P3`, `blocked_pct`, QC + Client Sign-off song song, `trend_delta`, form Waiver ký kép, Office Export Center gọi `/kb/exports/*`, Risk Radar gắn owner) và `/app/pm/release-notes` (Generate + `client_summary` + Save as Doc).
  2. `src/projectbrain/server/static/modules/client_portal.js` [NEW]: `/app/portal` (Approved Docs, Release Notes `client_summary`, UAT Progress, nút bấm Client UAT Sign-off, form bình luận `client_visible`, form góp ý AI `client_visible`, nút 1-click tải `release-pack.zip`, bộ chọn ngôn ngữ).
  3. `src/projectbrain/server/static/modules/i18n.js` [NEW]: từ điển `en`/`vi`/`ja` gọn nhẹ đồng bộ với `account_persona_profiles.ui_preferences_json.locale`.
  4. `src/projectbrain/server/static/index.html` & `src/projectbrain/server/static/app.js` [MOD]: đăng ký đủ toàn bộ 11 SPA routes mới, gắn `feedback_widget.js` lên mọi thẻ AI (`PM Search`, `PM Copilot`, `Spec Studio`, `QC Oracle`, `Diff-to-Tests`, `Doc Semantic Diff`), tự động điều hướng tài khoản `client` (`portal:only`) về `/app/portal`.
- **Kiểm chứng**: `node --check src/projectbrain/server/static/modules/pm_release_hub.js src/projectbrain/server/static/modules/client_portal.js src/projectbrain/server/static/modules/i18n.js` + kiểm tra toàn bộ 11 SPA routes trả HTTP 200.

#### `TASK-V31-24` & Checkpoint `CP-5` — Final Security, Multi-DB & 35-AC Release Gate (`SEQ-VERIFY`, Channel B — `gemini-4-carbon`)
- **Phạm vi**:
  1. `tests/test_security_dms_v2.py` [NEW]: kiểm tra toàn bộ vector tấn công `AC-SEC-01..06` (không bypass `/docs/*`, 5 router mới đều mount sạch, `portal:only` default-deny trên REST & MCP + chặn `/kb/exports/*` + đúng 3 POST whitelist + `409` khi ký đè UAT, cross-tenant `project_id` mismatch `403`, self-approval & seed token `403`, ZIP bomb/magic bytes/XXE/path traversal/symlink `400`, SSRF IMDS/redirect chặn, HMAC replay > 300s & trùng nonce `401`, `.xlsx` formula escape `'`, `brain.oracle` không bị prompt injection ghi đè, hash-chain `chain_valid == True`).
  2. `tests/test_e2e_v31_suite.py` [NEW]: kịch bản E2E trọn vòng đời: `Upload -> Mandatory Approve -> Publish -> BA Requirements & Re-anchor v2 -> OpenAPI Impact -> QC Diff-to-Test & UAT Clone + Client Sign-off -> M8 Feedback -> Approve LR-001 -> AI Retrieval Attribution -> Doc v3 Staleness & 3-Step Purge -> PM Release Gate + Dual Waiver -> Portal Release Pack ZIP`.
  3. Chạy hồi quy toàn bộ kho kiểm thử (`228+` baseline + toàn bộ test `v3.1.0`).
- **Kiểm chứng `CP-5`**: `pytest -v` (100% xanh, `35/35` ACs đạt, `0` lỗi hồi quy).

---

## 6. Bảng Truy vết Đầy đủ 35 Tiêu chí Nghiệm thu (`AC-*` 35/35 Traceability)

| Nhóm | AC ID | Mô tả ngắn | Tác vụ Triển khai | Tác vụ / Cột mốc Kiểm chứng |
| :--- | :--- | :--- | :--- | :--- |
| **DMS v2** | `AC-DMS-01` | Paginated `/content` & safe `/download` (DOCX cover + sandbox headers) | `T03`, `T07` | `CP-1`, `CP-2`, `T24` |
| **DMS v2** | `AC-DMS-02` | Source-scoped `UNIQUE`, PG view `source_id`, rich `/diff` (REST+MCP) | `T01`, `T03`, `T07`, `T22` | `CP-1`, `CP-2`, `T24` |
| **DMS v2** | `AC-DMS-03` | Non-destructive Rollback (`0 OCR`, smart vector reuse, lineage, audit) | `T03`, `T07` | `CP-1`, `CP-2`, `T24` |
| **DMS v2** | `AC-DMS-04` | Immutability `409`, optimistic lock, baseline-protected archive/restore | `T01`, `T03`, `T04`, `T07` | `CP-1`, `CP-2`, `T24` |
| **DMS v2** | `AC-DMS-05` | Draft-isolated lifecycle (no RAG leak) & visibility-scoped comments | `T04`, `T07` | `CP-1`, `CP-2`, `T24` |
| **DMS v2** | `AC-DMS-06` | Release Baselines, immutable `freeze` (`409`) & CR `compare` delta | `T04`, `T07` | `CP-1`, `CP-2`, `T24` |
| **DMS v2** | `AC-DMS-07` | Pre-drop `promote_branch_documents`, `dry_run`, compensating rollback | `T03`, `T05`, `T07` | `CP-1`, `CP-2`, `T24` |
| **DMS v2** | `AC-DMS-08` | `upload-batch`/`sync-docs`, `search-history`, translation stale, pinning | `T01`, `T03`, `T07`, `T22` | `CP-1`, `CP-2`, `T24` |
| **DMS v2** | `AC-DMS-09` | Modular Document Hub UI (`/app/docs`, Diff Viewer, Prefill, Restore) | `T08`, `T09` | `CP-2`, `T24` |
| **Security** | `AC-SEC-01` | No `/docs/*` bypass, `portal:only` default-deny + 3 POST whitelist | `T06`, `T21` | `CP-2`, `T24`, `CP-5` |
| **Security** | `AC-SEC-02` | Cross-tenant `project_id` isolation, persona privilege & PAT scope | `T06` | `CP-2`, `T24`, `CP-5` |
| **Security** | `AC-SEC-03` | No self-approval, no default seed token signing, valid hash-chain audit | `T04`, `T06` | `CP-1`, `CP-2`, `T24` |
| **Security** | `AC-SEC-04` | Regex, magic bytes, ZIP bomb, `defusedxml` XXE, path jail, `.xlsx` `'` | `T02`, `T05`, `T11`, `T20` | `CP-1`, `CP-3`, `T24` |
| **Security** | `AC-SEC-05` | Outbound SSRF/IMDS block, HMAC 300s + nonce webhook, encrypted secrets | `T02`, `T13`, `T16` | `CP-3`, `CP-4`, `T24` |
| **Security** | `AC-SEC-06` | DOMPurify XSS, Vis.js DOM tooltip, `HttpOnly` cookie, Oracle priority | `T06`, `T08`, `T09`, `T11`, `T16`, `T18` | `CP-2`, `CP-4`, `T24` |
| **PM Hub** | `AC-PM-01` | Segmented `P0..P3` Release Gate, `blocked_pct`, `trend_delta`, dual Waivers | `T20`, `T23` | `T20`, `T24`, `CP-5` |
| **PM Hub** | `AC-PM-02` | Auto Release Notes + audience-filtered `client_summary` + Save as Doc | `T20`, `T23` | `T20`, `T24`, `CP-5` |
| **PM Hub** | `AC-PM-03` | Project-jailed `/kb/exports/list` & `/download` + Office Export UI | `T20`, `T23` | `T20`, `T24`, `CP-5` |
| **PM Hub** | `AC-PM-04` | 5 `TrackerBridgePlugin` adapters + bidirectional HMAC `retest_ready` | `T02`, `T13`, `T15` | `CP-3`, `CP-4`, `T24` |
| **BA Suite** | `AC-BA-01` | Requirements + revisions + 1-click Re-anchor keeping all links | `T10`, `T14`, `T17` | `CP-3`, `CP-4`, `T24` |
| **BA Suite** | `AC-BA-02` | Interactive RTM (`UATStatusProvider`) + formula-safe `.xlsx` export | `T10`, `T14`, `T17` | `CP-3`, `CP-4`, `T24` |
| **BA Suite** | `AC-BA-03` | Backward-compat `PMDocRequest` 8+ templates + `save_as_doc` | `T04`, `T17`, `T20` | `CP-4`, `T20`, `T24` |
| **BA Suite** | `AC-BA-04` | Doc Impact + structural OpenAPI breaking-change + single-fetch subgraph | `T01`, `T05`, `T10`, `T14`, `T17` | `CP-3`, `CP-4`, `T24` |
| **QC Suite** | `AC-QC-01` | Visual v3.0 QA UI (ETL, Vis.js Flow, Oracle Judge, DAG/Cache — no `<pre>`) | `T18` | `CP-4`, `T24` |
| **QC Suite** | `AC-QC-02` | Diff-to-Testcase LLM + zero-key EN/VI/JA heuristic (`provider_used`) | `T11`, `T15`, `T18` | `CP-3`, `CP-4`, `T24` |
| **QC Suite** | `AC-QC-03` | UAT Clone (`retest_failed_and_impacted`/`carry_passed`/`full`) + Sign-off | `T11`, `T15`, `T18` | `CP-3`, `CP-4`, `T24` |
| **QC Suite** | `AC-QC-04` | Unified `v3_rca_incidents` on `_PROJECT_ROOT_TABLES` + Triage Board | `T01`, `T11`, `T13`, `T15`, `T18` | `CP-3`, `CP-4`, `T24` |
| **Portal** | `AC-ROLE-01` | `/app/portal`, i18n `en`/`vi`/`ja`, Client comment/feedback/sign-off, ZIP | `T06`, `T21`, `T23` | `T21`, `T24`, `CP-5` |
| **Portal** | `AC-ROLE-02` | Tech Lead Approval Queue (`supersedes_doc_keys`) & bounded Persona Switch | `T06`, `T08`, `T09`, `T23` | `CP-2`, `T24`, `CP-5` |
| **Portal** | `AC-ROLE-03` | 10 new CLI commands & 9 new MCP tools (+ `source_id` on 2 legacy tools) | `T22` | `T22`, `T24`, `CP-5` |
| **M8 Learn** | `AC-LEARN-01` | Feedback capture & `/from-comment` with immutable auth attribution | `T12`, `T16`, `T19` | `CP-3`, `CP-4`, `T24` |
| **M8 Learn** | `AC-LEARN-02` | Mandatory approval, conflict/supersede, audience isolation, Oracle guard | `T11`, `T12`, `T16`, `T20` | `CP-3`, `CP-4`, `T24` |
| **M8 Learn** | `AC-LEARN-03` | Dual-layer HSG (`salience=0.95`, `skip_simhash_dedup`), doc staleness | `T03`, `T12`, `T16` | `CP-3`, `CP-4`, `T24` |
| **M8 Learn** | `AC-LEARN-04` | Accountability ledger (`/learning/attribution` CSV/XLSX + MCP trace) | `T12`, `T16`, `T19`, `T22` | `CP-3`, `CP-4`, `T24` |
| **M8 Learn** | `AC-LEARN-05` | Deduplicated `learned_rule_votes` (`>=2` users) + 3-step Full HSG Purge | `T01`, `T12`, `T16`, `T19` | `CP-3`, `CP-4`, `T24` |

**Tổng độ phủ Acceptance Criteria**: **`35 / 35` (`100%`)**.

---

## 7. Bảng Điều phối Dual-Channel Orchestrator (`HYBRID_60_DESKTOP` + Periodic Table)

Tuân thủ chuẩn [`multi-agent-orchestrator`](file:///Users/macbbook/SourceCodes/Project-Brain/.agents/skills/multi-agent-orchestrator/SKILL.md):
- **Tối đa 1 tác vụ Channel A (`gemini-desktop-app`, `$0.00` AGY API spend) trong mỗi `parallel_group`** để đạt ~60% khối lượng tính toán nặng trên Desktop và ~40% qua AGY Subagents chạy đồng thời trong cùng lượt.
- **Channel B**: `gemini-4-hydrogen` cho các builder biên hẹp (`<= 3` tệp nguồn), `gemini-4-neon` cho multi-file (`>= 4` tệp) hoặc fallback `API_ONLY_100` / Circuit Breaker Stage 2 (`retry == 2`), và **khóa cứng `gemini-4-carbon` (`high`)** cho các tác vụ bảo mật trọng yếu (`TASK-V31-06`, `TASK-V31-24` & Stage 6 Security Audit — Rule 1).

| Wave / Group | Task ID | Vai trò (Persona) | Chế độ `HYBRID_60_DESKTOP` (Channel & Model) | Fallback `API_ONLY_100` | Lý do Định tuyến |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `W1 / SEQ-DB` | `TASK-V31-01` | `builder` (DB/Migration) | **Channel A**: `gemini-desktop-app` (`$0.00`) | `gemini-4-neon` (`high`) | Tuần tự, 4 tệp lõi Multi-DB + SQLite/PG view |
| `W1 / SEQ-CTR` | `TASK-V31-02` | `builder` (Contracts) | **Channel A**: `gemini-desktop-app` (`$0.00`) | `gemini-4-neon` (`high`) | Tuần tự, khóa ABCs & security guard primitives |
| `W1 / WAVE1-ENGINES` | `TASK-V31-03` | `builder` (DMS Core) | **Channel A**: `gemini-desktop-app` (`$0.00`) | `gemini-4-neon` (`high`) | Primary heavy engine trong `WAVE1-ENGINES` (1/1 Channel A) |
| `W1 / WAVE1-ENGINES` | `TASK-V31-04` | `builder` (Governance) | **Channel B**: `gemini-4-hydrogen` (`high`) | `gemini-4-hydrogen` (`high`) | `<= 3` tệp nguồn, chạy song song cùng `T03` |
| `W1 / WAVE1-ENGINES` | `TASK-V31-05` | `builder` (Graph/Linker) | **Channel B**: `gemini-4-hydrogen` (`medium`) | `gemini-4-hydrogen` (`medium`) | `3` tệp nguồn, chạy song song cùng `T03` |
| `W1 / SEQ-SEC-IAM` | `TASK-V31-06` | `security-builder` (IAM) | **Channel B**: **`gemini-4-carbon` (`high`)** | **`gemini-4-carbon` (`high`)** | **Rule 1 Security Locked** (Sequential Gate trước `T07`/`T08`) |
| `W1 / WAVE1-API-UI` | `TASK-V31-07` | `builder` (DMS Routes) | **Channel A**: `gemini-desktop-app` (`$0.00`) | `gemini-4-hydrogen` (`high`) | Primary backend route builder trong `WAVE1-API-UI` (1/1 Channel A) |
| `W1 / WAVE1-API-UI` | `TASK-V31-08` | `ui-builder` (SPA Bridge) | **Channel B**: `gemini-4-neon` (`medium`) | `gemini-4-neon` (`medium`) | `5` tệp (`>= 4`) SPA shell + ES Module bridge, song song cùng `T07` |
| `W1 / SEQ-DOCHUB` | `TASK-V31-09` | `ui-builder` (Doc Hub) | **Channel B**: `gemini-4-hydrogen` (`medium`) | `gemini-4-hydrogen` (`medium`) | `3` tệp UI tốc độ cao (198 tok/s), sau `T07` & `T08` |
| `W2 / WAVE2-ENGINES` | `TASK-V31-10` | `builder` (BA/RTM) | **Channel B**: `gemini-4-hydrogen` (`high`) | `gemini-4-hydrogen` (`high`) | `1` tệp nguồn, song song trong `WAVE2-ENGINES` |
| `W2 / WAVE2-ENGINES` | `TASK-V31-11` | `builder` (QC/UAT) | **Channel B**: `gemini-4-hydrogen` (`high`) | `gemini-4-hydrogen` (`high`) | `3` tệp nguồn, song song trong `WAVE2-ENGINES` |
| `W2 / WAVE2-ENGINES` | `TASK-V31-12` | `builder` (M8 Learning) | **Channel A**: `gemini-desktop-app` (`$0.00`) | `gemini-4-neon` (`high`) | Primary heavy engine (HSG quarantine + 3-step purge, 1/1 Channel A) |
| `W2 / WAVE2-ENGINES` | `TASK-V31-13` | `builder` (Trackers) | **Channel B**: `gemini-4-hydrogen` (`high`) | `gemini-4-hydrogen` (`high`) | `3` tệp nguồn, song song trong `WAVE2-ENGINES` |
| `W2 / WAVE2-APIS` | `TASK-V31-14` | `builder` (BA API) | **Channel B**: `gemini-4-hydrogen` (`medium`) | `gemini-4-hydrogen` (`medium`) | `1` tệp nguồn, song song trong `WAVE2-APIS` |
| `W2 / WAVE2-APIS` | `TASK-V31-15` | `builder` (QC API) | **Channel B**: `gemini-4-hydrogen` (`medium`) | `gemini-4-hydrogen` (`medium`) | `1` tệp nguồn, song song trong `WAVE2-APIS` |
| `W2 / WAVE2-APIS` | `TASK-V31-16` | `builder` (M8 API/Prompt) | **Channel A**: `gemini-desktop-app` (`$0.00`) | `gemini-4-neon` (`high`) | Primary builder trong `WAVE2-APIS` (nonce injection + audience filter) |
| `W2 / WAVE2-UI` | `TASK-V31-17` | `ui-builder` (BA UI) | **Channel B**: `gemini-4-hydrogen` (`medium`) | `gemini-4-hydrogen` (`medium`) | `3` tệp UI, song song trong `WAVE2-UI` |
| `W2 / WAVE2-UI` | `TASK-V31-18` | `ui-builder` (QC UI) | **Channel A**: `gemini-desktop-app` (`$0.00`) | `gemini-4-hydrogen` (`high`) | Primary heavy UI (Vis.js DOM nodes + ETL + Oracle, 1/1 Channel A) |
| `W2 / WAVE2-UI` | `TASK-V31-19` | `ui-builder` (M8 UI) | **Channel B**: `gemini-4-hydrogen` (`medium`) | `gemini-4-hydrogen` (`medium`) | `2` tệp UI, song song trong `WAVE2-UI` |
| `W3 / WAVE3-BACKEND` | `TASK-V31-20` | `builder` (PM Hub) | **Channel A**: `gemini-desktop-app` (`$0.00`) | `gemini-4-neon` (`high`) | Primary heavy backend trong `WAVE3-BACKEND` (1/1 Channel A) |
| `W3 / WAVE3-BACKEND` | `TASK-V31-21` | `builder` (Portal API) | **Channel B**: `gemini-4-hydrogen` (`high`) | `gemini-4-hydrogen` (`high`) | `3` tệp nguồn, song song cùng `T20` trong `WAVE3-BACKEND` |
| `W3 / WAVE3-PARITY-UI` | `TASK-V31-22` | `builder` (MCP & CLI) | **Channel B**: `gemini-4-hydrogen` (`high`) | `gemini-4-hydrogen` (`high`) | `2` tệp nguồn (gọi `pm_release.py` của `T20`), song song cùng `T23` |
| `W3 / WAVE3-PARITY-UI` | `TASK-V31-23` | `ui-builder` (Final UI) | **Channel A**: `gemini-desktop-app` (`$0.00`) | `gemini-4-neon` (`medium`) | Primary 5-file UI integration trong `WAVE3-PARITY-UI` (1/1 Channel A) |
| `W3 / SEQ-VERIFY` | `TASK-V31-24` | `security-auditor` & E2E | **Channel B**: **`gemini-4-carbon` (`high`)** | **`gemini-4-carbon` (`high`)** | **Rule 1 Security Locked**: Attack suite `AC-SEC-01..06` + 35-AC gate |

- **Phân bổ tổng thể**: **9 tác vụ Channel A** (~58–60% khối lượng token nặng ở `$0.00` AGY API spend, nghiêm ngặt `<= 1` Channel A / mỗi trong **7 `parallel_group`**) · **12 tác vụ Channel B `gemini-4-hydrogen`** (`<= 3` tệp nguồn) · **1 tác vụ Channel B `gemini-4-neon`** (`T08`, 5 tệp) · **2 tác vụ Channel B `gemini-4-carbon` (Security Locked)**.
- **Circuit Breaker chuẩn**: `retry 1` → `gemini-4-hydrogen (xhigh)` · `retry 2` → `gemini-4-neon (high/xhigh)` · `retry >= 3` → `gemini-4-carbon (high)`.

---

## 8. Bảng Rủi ro & Biện pháp Giảm thiểu (Risks & Mitigations)

| Rủi ro (Risk) | Mức độ | Tác vụ Ảnh hưởng | Biện pháp Giảm thiểu (Mitigation) |
| :--- | :---: | :--- | :--- |
| **Q1 Mandatory Approval làm gãy 228+ baseline tests** (gọi bootstrap/upload không kèm auth rồi tìm ngay memory `active`) | **High** | `T04`, `T07`, `T21` | Thực thi nghiêm **Backward Compatibility Guard**: chỉ auto-seed `project_governance_policies` và ép `draft` khi `PB_REQUIRE_REST_AUTH=true` OR `PB_REQUIRE_DOC_APPROVAL=true` OR `auth_method == "session"` / request đã xác thực. Kiểm tra hồi quy ngay tại `CP-1` và `CP-2`. |
| **SQLite vs PostgreSQL DDL / View lệch cột hoặc `?` trong string literal** | **High** | `T01`, `T03` | Nâng cấp `translate_query()` thành quote-aware ngay ở `T01`; dùng ANSI `ON CONFLICT (...) DO UPDATE`; đặt cột v2 **sau** `resolved_tier` trên PG view kèm `b.source_id = r.source_id`; viết test kiểm tra DDL không chứa cú pháp SQLite-only tại `T01`. |
| **Mất dữ liệu tài liệu nhánh con khi `promote_branch_to_root()` xóa overlay schema** | **Critical** | `T03`, `T05`, `T07` | Chạy `promote_branch_documents()` **TRƯỚC** `GraphStore.promote_branch_to_root()`, hỗ trợ `dry_run=true`, lưu snapshot `promoted_doc_ids` để compensating rollback nguyên tử nếu graph promote ném ngoại lệ. |
| **Đụng độ file `server/api.py` giữa Wave 1, Wave 2 và Wave 3** | **High** | `T06`, `T14..16`, `T21` | `T06` cài `_include_optional_v31_routers(app)` nạp động 5 router mới qua `importlib`; các tác vụ tạo route không bao giờ chỉnh `api.py`; `T24` assert cả 5 router đều hoạt động (0 `ImportError`). |
| **Rò rỉ quy tắc `internal` của `M8` sang `client_summary` hoặc HSG `hsg_query()`** | **Critical** | `T12`, `T16`, `T20` | Lọc cứng `memories.meta` ngay trong `hsg_query()`/`_memory_matches_source_target()`, cưỡng chế `visibility_filter='client_visible'` theo **đối tượng nhận đầu ra** khi sinh `client_summary` và trên `/portal/*`, chạy đủ 3 bước Full HSG Purge (`deleteVectors` + `q.del_mem` + `invalidate_source_query_cache`). |
| **Hồi quy SPA `app.js` (8.317 dòng) khi chuyển `<script type="module">` và `HttpOnly` cookie** | **Medium** | `T08`, `T09`, `T23` | Tách toàn bộ mã mới vào `static/modules/*.js` giao tiếp qua `window.PBWorkbench`, chỉ sửa tối thiểu hàm hook `normalizePathname`/auth fetch trong `app.js`, giữ tương thích ngược mọi route cũ `/app/overview..`. |
| **Thiếu gói `defusedxml` hoặc mất mạng khi chạy offline/zero-key** | **Medium** | `T01`, `T11`, `T12` | Khai báo `defusedxml>=0.7.1` ở `T01`; mọi engine AI (`diff`, `diff-to-tests`, `M8 retrieval`, `oracle`) đều có đường dẫn zero-key deterministic/local fallback và trả minh bạch `provider_used`/`fallback_reason`. |
