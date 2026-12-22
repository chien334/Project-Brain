# UI QA Automation

## Tiếng Việt

Bộ tự động hóa chạy Chrome headless qua CDP, dùng tài khoản tạm và không tốn token AI (`$0.00`). Chạy đầy đủ 139 case và các video HD `.mp4`:

```bash
node scripts/qa/run_all_ui_qa.mjs
```

CI regression nhanh, không quay video:

```bash
node scripts/qa/run_all_ui_qa.mjs --no-video
```

Chỉ chạy kiểm thử bảo mật và AI adversarial:

```bash
node scripts/qa/run_all_ui_qa.mjs --suite=13,14
```

Trace hành động đã được làm sạch secret có thể kiểm tra/chạy lại:

```bash
node scripts/qa/run_all_ui_qa.mjs --replay=docs/qa/recorded_actions.json
```

Báo cáo nằm trong `docs/qa/qa_report.json`, `docs/qa/ui_test_results.md`, `docs/qa/recorded_actions.json` và `docs/qa/automation_replay.md`. Tài khoản `qa_*` luôn được cleanup và verify-clean trong `finally`.

## English

The runner launches headless Chrome through CDP, provisions ephemeral QA accounts, and uses no AI tokens (`$0.00`). Run all 139 cases and HD `.mp4` evidence:

```bash
node scripts/qa/run_all_ui_qa.mjs
```

Fast CI regression without video:

```bash
node scripts/qa/run_all_ui_qa.mjs --no-video
```

Security and AI adversarial suites only:

```bash
node scripts/qa/run_all_ui_qa.mjs --suite=13,14
```

Use `--replay=...` to validate a sanitized action trace and re-run its matching suites. Reports are written under `docs/qa/`.
