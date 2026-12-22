---
name: pb-code-and-test
description: Grounded minimal coding and structured test case design backed by ProjectBrain specs (11-group taxonomy), learned rules, pitfalls, and RTM.
---

# `pb-code-and-test` — Grounded Coding & Test Case Design

Implement minimal, contract-safe changes and design thorough test matrices grounded in ProjectBrain docs and rules. Works for `developer`, `dev_fe`, `dev_be`, `tech_lead`, `ba`, and `qc`.

## Scope Guard
- Confirm `project_id`, `source_id`, and `branch`. Keep edits minimal and strictly inside assigned files.
- If `projectbrain_list_sources` returns empty, **stop** and ask an Admin/Tech Lead to initialize the hub via the UI Live Graph Builder.
- Never invent API fields, error codes, or business rules not backed by specs or source files.

## Workflow

### 1. Ground in Specs, Rules & Pitfalls (All Roles)
- `projectbrain_list_sources(project_id="<project_id>")`
- `projectbrain_discover_documents(query="<feature>", project_id="<project_id>", folder_prefix="<group>", top_k=10)` — filter by 11-group taxonomy: `/01-requirements`, `/02-design`, `/05-testing-qa`, `/10-client-qa` (omit `folder_prefix` if unsure).
- `projectbrain_get_document_content(doc_key="<doc_key>", project_id="<project_id>", unit_offset=0, unit_limit=50)`
- `projectbrain_query_learned_rules(project_id="<project_id>", query="<feature>", limit=15)`
- `projectbrain_get_project_pitfalls(project_id="<project_id>", source_id="<source_id>")`

### 2. Trace Existing Code, Contracts & RTM
- **Dev roles** (`developer`, `dev_fe`, `dev_be`, `tech_lead`):
  - `projectbrain_query_codegraph(project_id="<project_id>", query="<symbol>", follow_connections=True, source_id="<source_id>")`
- **Fallback for `ba`/`qc`/`pm`**:
  - `projectbrain_hybrid_query(query="<feature>", project_id="<project_id>", source_id="<source_id>", include_shared_docs=True)`
- **All roles**:
  - `projectbrain_trace_code_and_docs(target="<feature_or_route>", project_id="<project_id>", source_id="<source_id>", include_shared_docs=True)`
  - `projectbrain_cross_source_impact(project_id="<project_id>", target="<symbol_or_route>", source_id="<source_id>")`
- **Optional RTM check** (`developer`, `dev_be`, `ba`, `qc`, `tech_lead`, `pm` — skip on `dev_fe`):
  - `projectbrain_query_rtm(project_id="<project_id>", branch="main", filter_mode="all", limit=50)`

### 3. Implement & Design Tests
- Apply the smallest change preserving existing patterns, auth/RBAC checks, and cross-source contracts.
- Cover all 5 test categories: `Happy`, `Boundary`, `Negative`, `RBAC`, and `Regression`.
- Run relevant syntax/unit checks if editing code.

### 4. Post-Edit Sync & Pitfall Capture (Optional, Role-Safe)
- **Dev roles only** (after code edits): `projectbrain_sync_graphify(project_id="<project_id>", source_id="<source_id>", upgrade_mode="delta", auto_link_sources=True)`
- **Optional** (skip on `ba`) if a reusable pitfall was discovered: `projectbrain_report_mistake(summary="<concise trap>", subject="<module>", severity="medium", project_id="<project_id>", source_id="<source_id>")`

## Required Output Format
1. **Spec & Contract Alignment** — Matched `doc_key`s, learned rules, pitfalls, and RTM IDs (or noted gaps).
2. **Minimal Safe Code Change Plan** — Exact `file:line` edits and cross-source impacts.
3. **Test Case Design Matrix** — Markdown table:
   `| TC-ID | Category | Input | Expected | Target File |`
   (`Category`: `Happy` / `Boundary` / `Negative` / `RBAC` / `Regression`).
