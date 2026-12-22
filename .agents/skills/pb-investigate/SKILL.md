---
name: pb-investigate
description: Investigate bugs or source code, trace call flows, check cross-source blast radius, and surface past pitfalls and specs before planning a fix.
---

# `pb-investigate` — Bug & Source Investigation

Read-only, evidence-first investigation for any ODC role (`developer`, `dev_fe`, `dev_be`, `tech_lead`, `ba`, `qc`). Optimized for small/local LLMs: follow steps in order, cite exact `file:line`, and never guess unseen code.

## Scope Guard
- Resolve `project_id`, `source_id`, and `branch` (e.g., `proj@backend:main`).
- Never invent files, symbols, or API behavior you did not read from MCP output or local disk.
- If `projectbrain_list_sources` returns empty, **stop** and ask an Admin/Tech Lead to initialize the hub via the UI Live Graph Builder (do not call admin setup tools).

## Workflow

### 1. Check Sources, Pitfalls & Learned Rules (Parallel, All Roles)
- `projectbrain_list_sources(project_id="<project_id>")`
- `projectbrain_get_project_pitfalls(project_id="<project_id>", source_id="<source_id>")`
- `projectbrain_query_learned_rules(project_id="<project_id>", query="<topic>", limit=15)`

### 2. Trace Call Flow & Blast Radius
- **Dev roles** (`developer`, `dev_fe`, `dev_be`, `tech_lead`):
  - `projectbrain_query_codegraph(project_id="<project_id>", query="<symbol>", follow_connections=True, source_id="<source_id>")`
  - `projectbrain_query_graphify(query="<symbol>", project_id="<project_id>", action="callers", target_symbol="<symbol>", source_id="<source_id>")` (repeat with `action="impact"` or `action="query"` as needed)
- **Fallback for `ba`/`qc`/`pm`** (no CodeGraph/Graphify access):
  - `projectbrain_hybrid_query(query="<topic>", project_id="<project_id>", source_id="<source_id>", include_shared_docs=True, relation_depth=1)`
- **All roles (cross-source & doc trace)**:
  - `projectbrain_cross_source_impact(project_id="<project_id>", target="<symbol_or_route>", source_id="<source_id>", relation_depth=2)`
  - `projectbrain_trace_code_and_docs(target="<symbol_or_route>", project_id="<project_id>", source_id="<source_id>", include_shared_docs=True)`

### 3. Check Relevant Specs & Clarifications (If Behavior Is Ambiguous)
- `projectbrain_discover_documents(query="<topic>", project_id="<project_id>", folder_prefix="/01-requirements", top_k=10)` (also check `/03-architecture` or `/10-client-qa`)
- `projectbrain_get_document_content(doc_key="<doc_key>", project_id="<project_id>", unit_offset=0, unit_limit=50)`

### 4. Verify Locally
- Open the exact local files reported above to confirm current line numbers, branches, and error handling before writing your conclusion.

## Required Output Format (Keep Concise)
1. **Root Cause / Call Flow (`file:line`)** — Ordered execution path and exact fault location (label hypotheses clearly if unverified).
2. **Blast Radius & Affected Services/Files** — Impacted symbols, routes, schemas, and cross-source consumers.
3. **Past Pitfalls & Relevant Specs** — Matching M8 pitfalls, learned rules, and spec/Q&A constraints with `doc_key`.
4. **Affected Tests & Safe Fix Plan** — Existing/missing test files and minimal safe fix steps (do not edit files unless asked).
