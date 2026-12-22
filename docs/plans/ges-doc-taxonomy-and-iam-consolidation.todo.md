# Master To-Do Board: `ges-doc-taxonomy-and-iam-consolidation`

- **Spec:** [`docs/specs/ges-doc-taxonomy-and-iam-consolidation.spec.md`](../specs/ges-doc-taxonomy-and-iam-consolidation.spec.md)
- **Plan:** [`docs/plans/ges-doc-taxonomy-and-iam-consolidation.plan.md`](./ges-doc-taxonomy-and-iam-consolidation.plan.md)
- **Branch:** `develop-ges`
- **Mode:** `HYBRID_OPENCODE`

## Planning
- [x] **D-01** — Inspect codebase, lock spec, plan DAG & To-Do board (`spec-engineer` / `task-planner`)

## Wave 1 — Foundation & Standalone Modules (Parallel)
- [x] **D-02** — `src/projectbrain/graphify_engine/doc_taxonomy.py` — 11-group / 36-type (+ `spec` alias) taxonomy & auto-classify (`lan/qwen4-coding`)
- [x] **D-03** — `src/projectbrain/server/static/modules/doc_server_picker.js` + `.css` — 2-column server picker & scaffold modal (`lan/qwen4-coding`)
- [x] **D-04** — `src/projectbrain/core/db.py` + `src/projectbrain/core/tenant_manager.py` — Dual-dialect `project_doc_folders` DDL (`gemini-4-helium`)
- [x] **D-05** — `default_roles_seed.json`, `presets.py`, `role_catalog.py`, `routes/auth.py` — Seed `docs:import_server`/`docs:manage_folders` & PM non-escalation (`gemini-4-neon`)
- [x] **D-06** — `src/projectbrain/server/static/modules/audit_console.js` — Admin-only `policy` tab (`Global Auth & Security Policy`) (`lan/qwen4-coding`)

## Wave 2 — Backend Engines, Routes & Hardening (Parallel)
- [x] **D-07** — `src/projectbrain/graphify_engine/doc_folders.py` — Virtual + safe physical folder scaffolding service (`gemini-4-helium`, depends: `D-02`, `D-04`)
- [x] **D-08** — `doc_versioning.py`, `doc_scope_engine.py`, `routes/doc_scope.py` — `doc_group` & subtree `folder_prefix` filters + batch overrides (`gemini-4-helium`, depends: `D-02`, `D-04`)
- [x] **D-09** — `src/projectbrain/server/routes/sources.py` — `/sources/taxonomy`, `/sources/workspace/*`, `/sources/folders*` + harden legacy scan/ingest (`gemini-4-neon`, depends: `D-02`, `D-05`, `D-07`, `D-08`)
- [x] **D-10** — `src/projectbrain/server/routes/pm_team.py` — Wire `actor_capabilities`, `legacy_roles`, custom caps summary (`gemini-4-helium`, depends: `D-05`)

## Wave 3 — Frontend Integration & IAM Consolidation (Parallel)
- [x] **D-11** — `doc_hub.js`, `doc_scope_picker.js` — Taxonomy hydration, `doc_group` + subtree filters, virtual folder tree, picker wiring (`gemini-4-helium`, depends: `D-02`, `D-03`, `D-08`, `D-09`)
- [x] **D-12** — `pm_team_workbench.js`, `persona_nav.js`, `help_guide.js`, `index.html`, `app.js` — Remove `Identity RBAC (cũ)`, redirect `/app/settings/iam` → `/app/pm/team`, Role Preset CRUD + Create/Edit User capability overrides (`gemini-4-helium`, depends: `D-05`, `D-06`, `D-10`)

## Wave 4 — Verification & Regression
- [x] **D-13** — `tests/test_doc_taxonomy_and_folders.py`, `tests/test_iam_consolidation.py`, `tests/test_dms_routes.py` — Full feature coverage & 589+ test regression check (`gemini-4-helium`, depends: `D-09`..`D-12`)
- [x] **D-HARDEN** — Security & review hardening (`F-01`, `F-02`, `F-03`, `F-04`, `F-06`, `F-07`, `F-08`/`P2-3`, `P2-2`, `P2-5`, `P2-6`) + `217/217` 13-suite regression + live GES service restart

## Post-Build Gate
- [x] **Security Audit Sign-off (D-16)** — Rule 1 Carbon re-audit (`gemini-4-carbon`, `high`) of `D-HARDEN` fixes — **`APPROVED`** (`0C / 0H / 0M`, `2` residual Low, `2` residual Info; `98/98` targeted pytest passed).
