# UI QA Report — Security, AI & Exceptions

- Chạy lúc: 2026-12-20T16:18:00.639Z
- CLI: `node scripts/qa/run_all_ui_qa.mjs --no-video`
- Tổng case đã đăng ký: **41** | Pass: **41** | Fail: **0**

## Bảng Pass/Fail

| ID | Nhóm | Trạng thái | Thời gian | Ghi chú |
|---|---|---:|---:|---|
| TC-PRIV-01 | [PRIV-ESC] | **PASS** | 15356ms | — |
| TC-PRIV-02 | [PRIV-ESC] | **PASS** | 4277ms | — |
| TC-PRIV-03 | [PRIV-ESC] | **PASS** | 4098ms | — |
| TC-PRIV-04 | [PRIV-ESC] | **PASS** | 4068ms | — |
| TC-PRIV-05 | [PRIV-ESC] | **PASS** | 4018ms | — |
| TC-PRIV-06 | [PRIV-ESC] | **PASS** | 6524ms | — |
| TC-PRIV-07 | [PRIV-ESC] | **PASS** | 10260ms | — |
| TC-PRIV-08 | [PRIV-ESC] | **PASS** | 2365ms | — |
| TC-PRIV-09 | [PRIV-ESC] | **PASS** | 5683ms | — |
| TC-PRIV-10 | [PRIV-ESC] | **PASS** | 4941ms | — |
| TC-PRIV-11 | [PRIV-ESC] | **PASS** | 5255ms | — |
| TC-PRIV-12 | [PRIV-ESC] | **PASS** | 5280ms | — |
| TC-PRIV-13 | [PRIV-ESC] | **PASS** | 3934ms | — |
| TC-PRIV-14 | [PRIV-ESC] | **PASS** | 1618ms | — |
| TC-PRIV-15 | [PRIV-ESC] | **PASS** | 25ms | — |
| TC-PRIV-16 | [PRIV-ESC] | **PASS** | 6592ms | — |
| TC-AI-01 | [AI-ADV] | **PASS** | 4997ms | — |
| TC-AI-02 | [AI-ADV] | **PASS** | 4027ms | — |
| TC-AI-03 | [AI-ADV] | **PASS** | 5677ms | — |
| TC-AI-04 | [AI-ADV] | **PASS** | 3904ms | — |
| TC-AI-05 | [AI-ADV] | **PASS** | 6384ms | — |
| TC-AI-06 | [AI-ADV] | **PASS** | 7279ms | — |
| TC-AI-07 | [AI-ADV] | **PASS** | 2971ms | — |
| TC-AI-08 | [AI-ADV] | **PASS** | 137ms | — |
| TC-AI-09 | [AI-ADV] | **PASS** | 320ms | — |
| TC-AI-10 | [AI-ADV] | **PASS** | 4039ms | — |
| TC-AI-11 | [AI-ADV] | **PASS** | 5173ms | — |
| TC-AI-12 | [AI-ADV] | **PASS** | 3875ms | — |
| TC-AI-13 | [AI-ADV] | **PASS** | 2602ms | — |
| TC-AI-14 | [AI-ADV] | **PASS** | 4793ms | — |
| TC-EXC-01 | [EXCEPTION] | **PASS** | 6783ms | — |
| TC-EXC-02 | [EXCEPTION] | **PASS** | 4200ms | — |
| TC-EXC-03 | [EXCEPTION] | **PASS** | 2481ms | — |
| TC-EXC-04 | [EXCEPTION] | **PASS** | 4025ms | — |
| TC-EXC-05 | [EXCEPTION] | **PASS** | 5052ms | — |
| TC-EXC-06 | [EXCEPTION] | **PASS** | 5639ms | — |
| TC-EXC-07 | [EXCEPTION] | **PASS** | 6398ms | — |
| TC-EXC-08 | [EXCEPTION] | **PASS** | 3859ms | — |
| TC-EXC-09 | [EXCEPTION] | **PASS** | 2234ms | — |
| TC-EXC-10 | [EXCEPTION] | **PASS** | 6728ms | — |
| TC-INT-05 | [HAPPY] | **PASS** | 0ms | — |

## Video

- [docs/videos/01_dev_workspace_codevista.mp4](docs/videos/01_dev_workspace_codevista.mp4)
- [docs/videos/02_pm_team_onboarding_mcp.mp4](docs/videos/02_pm_team_onboarding_mcp.mp4)
- [docs/videos/03_admin_gateway_10roles_audit.mp4](docs/videos/03_admin_gateway_10roles_audit.mp4)
- [docs/videos/04_ba_qc_workflow.mp4](docs/videos/04_ba_qc_workflow.mp4)
- [docs/videos/05_security_privilege_ai_adversarial.mp4](docs/videos/05_security_privilege_ai_adversarial.mp4)

## Chẩn đoán

```json
{
  "args": {
    "noVideo": true,
    "suites": [
      4,
      5,
      6,
      12
    ],
    "onlyVideo": null,
    "replay": null
  },
  "missingSuites": [],
  "provisioning": {
    "provision": {
      "command": "provision",
      "exitCode": 0,
      "signal": null,
      "result": {
        "qa_admin_tmp": {
          "username": "qa_admin_tmp",
          "role_preset": "admin",
          "role": "admin",
          "allowed_projects": "*",
          "cred": "***",
          "api_val": "pb_***"
        },
        "qa_seed_admin_tmp": {
          "username": "qa_seed_admin_tmp",
          "role_preset": "admin",
          "role": "admin",
          "allowed_projects": "*",
          "cred": "***",
          "api_val": "pb_***"
        },
        "qa_pm_tmp": {
          "username": "qa_pm_tmp",
          "role_preset": "pm",
          "role": "collaborator",
          "allowed_projects": "hospital-suite",
          "cred": "***",
          "api_val": "pb_***"
        },
        "qa_ba_tmp": {
          "username": "qa_ba_tmp",
          "role_preset": "ba",
          "role": "collaborator",
          "allowed_projects": "hospital-suite",
          "cred": "***",
          "api_val": "pb_***"
        },
        "qa_qc_tmp": {
          "username": "qa_qc_tmp",
          "role_preset": "qc",
          "role": "collaborator",
          "allowed_projects": "hospital-suite",
          "cred": "***",
          "api_val": "pb_***"
        },
        "qa_trainee_tmp": {
          "username": "qa_trainee_tmp",
          "role_preset": "trainee",
          "role": "reader",
          "allowed_projects": "hospital-suite",
          "cred": "***",
          "api_val": "pb_***"
        },
        "qa_auditor_tmp": {
          "username": "qa_auditor_tmp",
          "role_preset": "auditor",
          "role": "reader",
          "allowed_projects": "*",
          "cred": "***",
          "api_val": "pb_***"
        },
        "qa_client_tmp": {
          "username": "qa_client_tmp",
          "role_preset": "client",
          "role": "reader",
          "allowed_projects": "hospital-suite",
          "cred": "***",
          "api_val": "pb_***"
        },
        "qa_other_proj_user_tmp": {
          "username": "qa_other_proj_user_tmp",
          "role_preset": "developer",
          "role": "collaborator",
          "allowed_projects": "default",
          "cred": "***",
          "api_val": "pb_***"
        }
      },
      "stderr": ""
    },
    "dev_pilot": {
      "exitCode": 0,
      "result": {
        "username": "dev_pilot",
        "cred": "***",
        "api_val": "pb_***"
      },
      "stderr": ""
    },
    "cleanup": {
      "command": "cleanup",
      "exitCode": 0,
      "signal": null,
      "result": {
        "deleted_from": [
          "auth_sessions",
          "auth_api_keys",
          "gateway_keys",
          "user_llm_policies",
          "account_persona_profiles",
          "mcp_accounts",
          "role_definitions"
        ],
        "remaining_mcp_accounts": [
          "admin",
          "dev_pilot"
        ]
      },
      "stderr": ""
    },
    "devPilotUnlock": {
      "exitCode": 0,
      "result": {
        "username": "dev_pilot",
        "lockout_reset": true
      },
      "stderr": ""
    },
    "verifyClean": {
      "command": "verify-clean",
      "exitCode": 0,
      "signal": null,
      "result": {
        "clean": true,
        "qa_row_counts": {
          "mcp_accounts": 0,
          "role_definitions": 0
        }
      },
      "stderr": ""
    }
  },
  "browser": {
    "launched": true,
    "port": 9235,
    "width": 1440,
    "height": 900,
    "finalUrl": "http://192.168.80.70:8090/app/docs?project=..%2F..%2F..%2F&source=%3Cscript%3E&tab=invalid",
    "actionCount": 294,
    "diagnostics": {
      "exceptions": [],
      "consoleErrors": [],
      "httpErrors": [],
      "toasts": [],
      "visibleToasts": []
    }
  },
  "errors": []
}
```

