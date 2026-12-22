# GES ODC Gateway Smart Context A/B Benchmark Report (Live Mac Mini M5 Pro)
# Báo cáo Benchmark A/B Smart Context Distillation trên GES ODC Gateway (Mac Mini M5 Pro)

- **Benchmark ID:** `ges-macmini-ab-20261222T045958Z`
- **Timestamp (UTC):** `2026-12-22T04:59:58Z`
- **Gateway Endpoint:** `http://192.168.80.70:8090/v1/chat/completions` (`projectbrain-ges.service`)
- **Model Alias / Upstream:** `ges-coder-fast` → `macmini-m5` (`qwen4-coding`, context `60,000`, max input `56,000`)
- **Project Scope:** `my-project` (synthetic benchmark session)
- **Raw Data Artifact:** *(raw JSON omitted from public repo — summary preserved verbatim below)*

---

## 1. Executive Summary / Tóm tắt điều hành

**English:**
Live end-to-end A/B benchmarking through the deployed GES ODC Gateway (`:8090`) to the Mac Mini M5 Pro (`ges-coder-fast` / `qwen4-coding`) proves that Project-Brain's pure-CPU, zero-LLM-call **Smart Context Distillation** engine delivers **53.6% to 63.2% real upstream prompt-token reduction** and **1.90x to 2.32x faster cold prefill latency** on a realistic ~27.4k-token multi-turn coding agent session—while preserving **100% answer accuracy (6/6 checks passed)** and **99.6%–99.7% multi-turn KV/Prompt Cache reuse** (`~820–840 ms` warm follow-up latency).

**Tiếng Việt:**
Kết quả đo thực tế end-to-end qua GES ODC Gateway (`:8090`) nối trực tiếp tới Mac Mini M5 Pro (`ges-coder-fast` / `qwen4-coding`) khẳng định bộ **Smart Context Distillation** (thuần CPU, không gọi thêm LLM phụ) giúp **giảm 53.6% – 63.2% số prompt tokens thực tế gửi lên upstream** và **tăng tốc độ xử lý cold prefill gấp 1.90x – 2.32x** trên phiên coding agent ~27.4k tokens, trong khi **giữ nguyên 100% độ chính xác câu trả lời (6/6 pass)** và **duy trì tỷ lệ KV/Prompt Cache Hit 99.6% – 99.7%** ở lượt hỏi tiếp theo (độ trễ chỉ còn `~820–840 ms`).

---

## 2. Deployment & Schema Verification / Kiểm tra triển khai & DB

| Check / Hạng mục | Result / Kết quả | Details / Chi tiết |
| :--- | :---: | :--- |
| `projectbrain-ges.service` restart (`:8090`) | **PASS** | Active & healthy (`GET http://192.168.80.70:8090/health` → `200 OK`) |
| Legacy service isolation (`:8080`) | **PASS** | Untouched & healthy (`GET http://127.0.0.1:8080/health` → `200 OK`) |
| PostgreSQL `projectbrain_ges` schema | **PASS** | `gateway_audit_logs.cached_tokens` verified: `integer`, default `0`, nullable `YES` |
| Live audit persistence (`cached_tokens`) | **PASS** | Real `cached_tokens` (`0`, `27557`, `12852`, `10220`) persisted per request |
| Post-benchmark cleanup | **PASS** | `gw.smart_context_profile` restored to `off`; ephemeral gateway key & admin session revoked (`active_bench_keys = 0`) |

---

## 3. Benchmark Methodology / Phương pháp đo lường

A deterministic **17-message (~27,430 real upstream tokens)** coding agent session (`temperature=0`, `max_tokens=128`, `reasoning_effort="none"`, `stream=false`) was constructed with realistic agent clutter:

1. **System prompt** with a distinct cold-cache tag per mode (`[Bench-A3]`, `[Bench-B3]`, `[Bench-C3]`) so Turn 1 of every mode starts at **0.0% KV cache hit** with zero cross-mode cache contamination.
2. **Initial user goal:** Investigating an outpatient appointment booking retry regression in `services/booking_service.py`.
3. **2 unrelated earlier exploration tool reads:** `legacy/inventory_legacy.py` and `legacy/billing_archive.py`.
4. **3 repeated `read_file` tool calls** for `services/booking_service.py` (v1 & v2 superseded by v3 HEAD containing `MAX_RETRY_COUNT = 3`, `RETRY_BACKOFF_MS = 250`, and the exact line 103 off-by-one bug `while attempt < MAX_RETRY_COUNT - 1:`).
5. **2 noisy terminal CI/test outputs** (`run_terminal`) containing ANSI escape codes (`\x1b[32m...`), carriage-return (`\r`) progress-bar overwrite spam, excessive blank lines, and 85+ consecutive identical log lines each.
6. **1 older assistant turn** containing a stale `<think>...</think>` reasoning block.
7. **Turn 1 (Cold):** Asks for the exact integer values of `MAX_RETRY_COUNT` and `RETRY_BACKOFF_MS`, plus the exact off-by-one bug line in `book_appointment_with_retry`.
8. **Turn 2 (Warm Follow-up):** Appends Turn 1's assistant reply + a follow-up asking for the exact 1-line Python fix (`while attempt < MAX_RETRY_COUNT:`), sharing the exact Turn 1 prefix to measure real multi-turn KV/Prompt Cache reuse.

---

## 4. A/B Benchmark Results / Bảng so sánh kết quả A/B

### 4.1 Per-Turn Detailed Comparison (Live Mac Mini M5 Pro)

| Mode & Profile | Turn | Distilled | Est. Tokens (`Before → After`) | Est. Saved % | Dedup Tools | Actual Upstream `prompt_tokens` | Upstream Token Reduction vs `off` | `cached_tokens` (`Cache Hit %`) | `comp_tokens` / `total_tokens` | Wall Latency (`ms`) | Speedup vs `off` | Answer Accuracy |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **Mode A (`off`)** | Turn 1 (Cold) | `false` | `27,943 → 27,943` | `0.0%` | `0` | `27,430` | Baseline | `0` (`0.0%`) | `128` / `27,558` | **37,303.0 ms** | `1.00x` | **PASS** (`3`, `250`, L103) |
| **Mode A (`off`)** | Turn 2 (Warm) | `false` | `28,110 → 28,110` | `0.0%` | `0` | `27,601` | Baseline | `27,557` (**`99.8%`**) | `13` / `27,614` | **847.2 ms** | `1.00x` | **PASS** (1-line fix) |
| **Mode B (`balanced`, ~24k)** | Turn 1 (Cold) | `true` | `27,943 → 14,143` | **`49.4%`** | `2` | **`12,725`** | **`-53.6%`** (`-14,705`) | `0` (`0.0%`) | `128` / `12,853` | **19,586.4 ms** | **`1.90x`** (`-47.5%`) | **PASS** (`3`, `250`, L103) |
| **Mode B (`balanced`, ~24k)** | Turn 2 (Warm) | `true` | `28,109 → 14,309` | **`49.1%`** | `2` | **`12,896`** | **`-53.3%`** (`-14,705`) | `12,852` (**`99.7%`**) | `13` / `12,909` | **840.5 ms** | `1.01x` | **PASS** (1-line fix) |
| **Mode C (`weak_local`, ~12k)** | Turn 1 (Cold) | `true` | `27,943 → 11,311` | **`59.5%`** | `2` | **`10,093`** | **`-63.2%`** (`-17,337`) | `0` (`0.0%`) | `128` / `10,221` | **16,103.6 ms** | **`2.32x`** (`-56.8%`) | **PASS** (`3`, `250`, L103) |
| **Mode C (`weak_local`, ~12k)** | Turn 2 (Warm) | `true` | `28,114 → 11,482` | **`59.2%`** | `2` | **`10,263`** | **`-62.8%`** (`-17,338`) | `10,220` (**`99.6%`**) | `13` / `10,276` | **819.6 ms** | `1.03x` | **PASS** (1-line fix) |

### 4.2 2-Turn Session Aggregate & KV-Cache Footprint

| Metric / Chỉ số | Mode A (`off`) | Mode B (`balanced`) | Mode C (`weak_local`) |
| :--- | :---: | :---: | :---: |
| **2-Turn Total Upstream Prompt Tokens** | `55,031` | **`25,621`** (`-53.4%`) | **`20,356`** (`-63.0%`) |
| **2-Turn Total Wall Latency** | `38,150.2 ms` (`38.15 s`) | **`20,426.9 ms`** (`20.43 s`, **`1.87x`**) | **`16,923.2 ms`** (`16.92 s`, **`2.25x`**) |
| **Peak KV-Cache Context Slots Held** | `27,601` tokens | **`12,896`** tokens (**`2.14x`** density) | **`10,263`** tokens (**`2.69x`** density) |
| **Warm Turn 2 KV Cache Hit Rate** | `99.8%` | **`99.7%`** (prefix intact) | **`99.6%`** (prefix intact) |
| **Correctness (Turn 1 + Turn 2)** | `2/2 PASS` | **`2/2 PASS`** | **`2/2 PASS`** |

---

## 5. 7-Day Telemetry Verification (`GET /admin/gateway/settings`)

Verified immediately after the benchmark run against live `http://192.168.80.70:8090/admin/gateway/settings` (`smart_context_stats`):

```json
{
  "window_days": 7,
  "total_requests": 120,
  "distilled_requests": 12,
  "tokens_before_total": 336089,
  "tokens_after_total": 153497,
  "tokens_saved_total": 182592,
  "avg_saved_pct": 54.3,
  "deduped_tools_total": 24,
  "enriched_requests": 0,
  "prompt_tokens_total": 925763,
  "cached_tokens_total": 151553,
  "avg_cache_hit_pct": 16.4
}
```

- `avg_saved_pct` accurately reports **`54.3%`** across distilled traffic (`182,592` tokens saved).
- `cached_tokens_total` (`151,553`) and `avg_cache_hit_pct` (`16.4%` across the 7-day window including prior pre-column requests, and `99.6%–99.8%` on warm multi-turn sessions) flow cleanly from upstream `usage.prompt_tokens_details.cached_tokens` → `X-PB-Context-Cached-Tokens` / `X-PB-Context-Cache-Hit-Pct` headers → PostgreSQL `gateway_audit_logs.cached_tokens` → Admin Console 7-day analytics.

---

## 6. Engineering & ODC ROI Analysis / Phân tích hiệu quả đầu tư (ROI)

1. **Zero-Regression Accuracy / Không suy giảm độ chính xác:**
   - Even under aggressive **`weak_local`** (`-63.2%` upstream tokens), Stage 0 (ANSI/CR/log/stale-`<think>` stripping), Stage 1 (deduping superseded `read_file` calls while keeping HEAD verbatim), and Stage 2 (pruning unrelated `inventory_legacy.py` exploration while protecting query-relevant `booking_service.py`) preserved 100% of required constants (`MAX_RETRY_COUNT = 3`, `RETRY_BACKOFF_MS = 250`) and exact line 103 (`while attempt < MAX_RETRY_COUNT - 1:`).
2. **Cold Prefill Speedup (Mac Mini M5 Pro) / Tăng tốc xử lý lượt đầu:**
   - Cold Turn 1 dropped from **`37.30 s`** (`off`) to **`19.59 s`** (`balanced`, **-17.7s / 1.90x faster**) and **`16.10 s`** (`weak_local`, **-21.2s / 2.32x faster**). For a 20-developer ODC team running ~40 cold/branch-switch coding sessions per developer per day (800 sessions/day), `balanced` saves **~3.9 developer-hours/day** and `weak_local` saves **~4.7 developer-hours/day** of pure waiting time.
3. **KV-Cache Stability & Concurrency Multiplier / Ổn định KV Cache & tăng số phiên song song:**
   - Because distillation is deterministic and preserves message prefix stability across Turn 1 → Turn 2, Mac Mini M5 Pro achieved **`99.7%`** (`balanced`) and **`99.6%`** (`weak_local`) KV cache hit rates on Turn 2, delivering sub-second **`~820–840 ms`** warm replies.
   - Simultaneously, each active session occupies **`2.14x` less KV-cache memory** in `balanced` (`12.9k` vs `27.6k`) and **`2.69x` less KV-cache memory** in `weak_local` (`10.3k` vs `27.6k`), directly multiplying concurrent developer capacity on shared LAN hardware without KV-cache eviction thrashing.
4. **Low-VRAM Edge GPU Enablement / Tối ưu cho GPU VRAM thấp:**
   - Workstations with 8GB–16GB VRAM (typically capped at `12k–16k` context windows) would fail or truncate on raw `27.4k`-token agent histories (`off`), whereas `weak_local` compacts the session to `10.1k` real tokens—running smoothly with full accuracy.

### Recommended Profile Policy / Khuyến nghị cấu hình vận hành

| Deployment Profile / Môi trường | Recommended `smart_context_profile` | Rationale / Lý do |
| :--- | :---: | :--- |
| **Mac Mini M5 Pro Shared ODC Gateway (`:8090`)** | **`balanced`** (`24k` target) | Eliminates ANSI/log/stale-`<think>` noise & duplicate file reads (`-53.6%` tokens, `1.90x` faster cold prefill, `2.14x` KV concurrency, `99.7%` warm cache hit) with zero relevance pruning of active files below 24k. |
| **Low-VRAM / Air-Gapped Edge Nodes (8GB–16GB VRAM)** | **`weak_local`** (`12k` target) | Enforces hard `<=12k` window (`-63.2%` tokens, `2.32x` faster cold prefill, `2.69x` KV concurrency, `99.6%` warm cache hit) while preserving query-matched code and recent tool tails. |
