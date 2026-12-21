# Automation replay

Recorded **294** sanitized CDP actions.

## Chạy lại

```bash
node scripts/qa/run_all_ui_qa.mjs --replay=docs/qa/recorded_actions.json
```

Replay chỉ dùng trace để validate số bước và chọn các suite tương ứng; mỗi suite vẫn tự provision account và tự kiểm tra assertion để tránh tin tưởng mù vào trạng thái cũ.

## Suite trong trace

- ui-qa
