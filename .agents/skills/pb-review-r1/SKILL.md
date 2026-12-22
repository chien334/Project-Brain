---
name: pb-review-r1
description: Round-1 code review starting from git diff, checking logic, edge cases, cross-source impact, learned rules, M8 pitfalls, and missing tests.
---

# `pb-review-r1` — Round-1 Code Review

Fast, evidence-based Round-1 review for `developer`, `dev_fe`, `dev_be`, `tech_lead`, `ba`, and `qc`. Review **only** what you actually see in the diff and surrounding files.

## Scope Guard
- Start from real diff output (`git diff`, `git diff --cached`, or target PR/commit diff). **Never** guess unseen code.
- If `projectbrain_list_sources` returns empty, note it and continue with local diff review (do not call admin setup tools).
- Report concrete defects with exact `file:line` and actionable fixes; skip style nitpicks unless they hide bugs.

## Workflow

### 1. Inspect Diff & Surrounding Context
- Run `git diff --stat` and `git diff` (or read changed files directly when reviewing staged/committed changes).
- List every changed symbol, API route, schema/DTO, permission check, and SQL query.

### 2. Cross-Check Impact, Pitfalls, Rules & Specs
- `projectbrain_list_sources(project_id="<project_id>")`
- `projectbrain_cross_source_impact(project_id="<project_id>", target="<changed_symbol_or_route>", source_id="<source_id>", relation_depth=2)`
- **Dev roles** (`developer`, `dev_fe`, `dev_be`, `tech_lead`):
  - `projectbrain_query_graphify(query="<changed_symbol>", project_id="<project_id>", action="callers", target_symbol="<changed_symbol>", source_id="<source_id>")` (also `action="impact"` for shared APIs/DTOs)
- **Fallback for `ba`/`qc`/`pm`**:
  - `projectbrain_trace_code_and_docs(target="<changed_symbol_or_route>", project_id="<project_id>", source_id="<source_id>", include_shared_docs=True)`
- `projectbrain_query_learned_rules(project_id="<project_id>", query="<changed_module>", limit=15)`
- `projectbrain_get_project_pitfalls(project_id="<project_id>", source_id="<source_id>")`
- `projectbrain_discover_documents(query="<changed_feature>", project_id="<project_id>", top_k=10)` (check `/01-requirements`, `/03-architecture`, `/08-security-compliance`) and `projectbrain_get_document_content(...)` when verifying ADR/spec/security compliance.

### 3. Round-1 Checklist
- **Logic & Null/Boundary**: Off-by-one, empty/null inputs, wrong conditions, unreachable branches.
- **State & Concurrency**: Race conditions, missing transactions/locks, non-idempotent retries, stale caches.
- **Contract & Cross-Source Drift**: Renamed/removed API fields, DTO/schema mismatch, breaking callers.
- **Error Handling**: Swallowed exceptions, wrong HTTP status codes, missing rollback/resource cleanup.
- **Security / DLP / RBAC Basics**: Injection, path traversal, auth/role bypass, tenant leak, exposed secrets/PII.
- **Missing Tests**: Untested Happy, Boundary, Negative, RBAC, or Regression paths.

## Required Output Format
1. **Verdict**: `APPROVE` | `APPROVE_WITH_NITS` | `REQUEST_CHANGES` (1–2 sentence summary).
2. **Findings Table** (ranked `P0` blocker → `P1` high → `P2` minor):
   `| Severity | File:Line | Checklist Axis | Issue & Impact | Concrete Fix |`
3. **Cross-Source & Pitfall Check** — Brief bullets citing checked callers, rules, pitfalls, and `doc_key`s.
4. **Missing Tests** — Exact scenarios and target test files needed.
