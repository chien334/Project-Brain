---
name: pb-estimate
description: Produce an executive-ready technical analysis doc and evidence-based PERT effort estimate grounded in ProjectBrain sources, impact radius, DB topology, and pitfalls.
---

# `pb-estimate` — Technical Analysis & Effort Estimation

Build an accurate, evidence-backed analysis and WBS estimate across `developer`, `dev_fe`, `dev_be`, `tech_lead`, `ba`, `qc`, and `pm`. Every estimate line must cite real repos, files, APIs, or pitfalls.

## Scope Guard
- Resolve `project_id` and target scope first. Use consistent units (`Hours` or `Man-Days`) across the whole table.
- If `projectbrain_list_sources` returns empty, **stop** and ask an Admin/Tech Lead to initialize the hub via the UI Live Graph Builder.
- Never invent ungrounded numbers or omit hidden risk drivers found in M8 pitfalls.

## Workflow

### 1. Map Scope, Requirements & Architecture Docs (All Roles)
- `projectbrain_list_sources(project_id="<project_id>")`
- `projectbrain_hybrid_query(query="<requirement>", project_id="<project_id>", include_shared_docs=True, relation_depth=1)`
- `projectbrain_discover_documents(query="<requirement>", project_id="<project_id>", folder_prefix="/01-requirements", top_k=15)` (also check `/02-design`, `/03-architecture`, `/10-client-qa`)
- `projectbrain_get_document_content(doc_key="<doc_key>", project_id="<project_id>", unit_offset=0, unit_limit=50)`

### 2. Measure Blast Radius, DB & Hidden Complexity
- `projectbrain_cross_source_impact(project_id="<project_id>", target="<feature_or_route>", relation_depth=2)`
- **Dev/TL roles** (`developer`, `dev_fe`, `dev_be`, `tech_lead`):
  - `projectbrain_query_codegraph(project_id="<project_id>", query="<module_or_symbol>", follow_connections=True)`
- **Fallback for `ba`/`qc`/`pm`**:
  - `projectbrain_trace_code_and_docs(target="<module_or_route>", project_id="<project_id>", include_shared_docs=True)`
- **Optional DB topology** (`developer`, `dev_be`, `tech_lead`, `pm` — skip on `dev_fe`/`ba`/`qc`):
  - `projectbrain_database_topology(project_id="<project_id>")`
- **All roles (risk buffer & constraints)**:
  - `projectbrain_get_project_pitfalls(project_id="<project_id>")`
  - `projectbrain_query_learned_rules(project_id="<project_id>", query="<domain>", limit=15)`

### 3. Compute Three-Point (PERT) Estimate
- Per task: `PERT = (O + 4M + P) / 6` (`O` = Optimistic, `M` = Most Likely, `P` = Pessimistic).
- Cover applicable layers: `FE`, `BE`, `DB`, `Agent`, `QA`, `Review`.
- Add explicit risk buffer justified by real M8 pitfalls, open Q&As, or cross-source coupling.

## Required Output Format
1. **Technical Scope & Affected Components** — Exact `source_id`s, repos, files, and APIs impacted (plus out-of-scope items).
2. **Architecture & Data Flow Changes** — Concise summary of contract, schema, UI, and integration deltas.
3. **WBS Effort Estimate Table** (`Hours` or `Man-Days`, include Total + Buffer row):
   `| Layer | Task | O | M | P | PERT | Evidence / Target |`
4. **Assumptions, Dependencies & Risk Buffer** — Bullet list citing concrete M8 pitfalls, open `/10-client-qa` items, external dependencies, and mitigation steps.
