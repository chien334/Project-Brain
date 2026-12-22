# ProjectBrain Client Kit — Universal Agent Instructions

Universal entry-point for **CodeVista**, **Codex**, **Cursor**, **Claude Code**, and **Antigravity** agents operating in a ProjectBrain-enabled repository.

---

## 1. Zero-Touch ProjectBrain Hub Gate (Read-Only Check)
Before planning or editing code:
1. Call `projectbrain_list_sources(project_id="<project_id>")` (read-only; safe for all ODC roles).
2. If empty or uninitialized, **stop** and ask an **Admin / Tech Lead** to run hub setup (`projectbrain_bootstrap_project_hub` — Admin/Tech Lead only, or the UI Live Graph Builder). Non-Admin/TL roles (`developer`, `dev_fe`, `dev_be`, `ba`, `qc`, `pm`) must **NOT** call `projectbrain_bootstrap_project_hub`.
   - *(Admin/Tech Lead optional preview)* `projectbrain_discover_workspace_sources(workspace_root=".")`
   - *(Admin/Tech Lead playbook reference)* `projectbrain_get_agent_setup_playbook(workspace_root=".")`

---

## 2. Multi-Source Tenant Conventions (`proj@source:branch`)
- **Composite IDs**: Scope queries and edits using `project_id` + `source_id` + `branch` (e.g., `my-app@backend-api:main`, `my-app@frontend-web:main`).
- **Shared Knowledge**: Project-wide specs, OpenAPI contracts, and ADRs live under `__shared__` (`my-app@__shared__`).
- **Scoped Retrieval**: Always pass `source_id`, `include_shared_docs=True`, and `relation_depth=1` to `projectbrain_hybrid_query` or `projectbrain_query`.
- **Cross-Source Impact Gate**: Before changing any API route, DTO, schema, or event, call `projectbrain_cross_source_impact(project_id="<project_id>", target="<symbol_or_route>", source_id="<source_id>")`.
- **M8 Learning (Rules & Pitfalls — All Roles)**: Before implementing or reviewing, call `projectbrain_query_learned_rules(project_id="<project_id>", query="<topic>")` and `projectbrain_get_project_pitfalls(project_id="<project_id>", source_id="<source_id>")` to avoid repeating known traps.
- **Post-Edit Delta Sync**: After modifying code in any sub-source (dev roles: `developer`/`dev_fe`/`dev_be`/`tech_lead`/`admin`), run:
  ```text
  projectbrain_sync_graphify(
    project_id="<project_id>",
    source_id="<source_id>",
    upgrade_mode="delta",
    auto_link_sources=True
  )
  ```
  After modifying shared specs or ADRs, run `projectbrain_upload_document(project_id="<project_id>", scope="project_shared", file_path="<doc_path>")` *(Admin/PM/Tech Lead/BA only; dev/qc roles should ask BA/Tech Lead/PM to upload shared docs)*.
  Standalone `projectbrain_auto_link_sources(project_id="<project_id>")` is *(Admin/Tech Lead only)*.

---

## 3. Skill & Sub-Skill Precedence (`SKILL.md` + `sub/*.md`)
1. Always load the target skill `.agents/skills/<skill>/SKILL.md` **AND** all `.agents/skills/<skill>/sub/*.md` files (excluding `README.md`).
2. **Precedence**: Rules in `sub/*.md` are project-specific overrides and **take precedence** over defaults in `SKILL.md`.
3. Never edit `SKILL.md` for repo-specific rules—add or update `.agents/skills/<skill>/sub/<topic>.md` instead (see [`pb-create-sub-skill.md`](./.agents/workflows/pb-create-sub-skill.md)).

---

## 4. Dynamic Agent & Persona Execution
- **Multi-Agent IDEs** (`invoke_subagent` in Antigravity, `Agent`/`Task` in Claude Code, subagents in Cursor): Spawn a dedicated role-based agent injected with `<skill>/SKILL.md`, all `<skill>/sub/*.md` overrides (excluding `README.md`), scoped ProjectBrain context (`proj@source:branch`), and disjoint target files (see [`pb-create-agent.md`](./.agents/workflows/pb-create-agent.md)).
- **Single-Agent IDEs** (e.g., Codex CLI or single-turn sessions): Adopt the same role persona step-by-step with identical skill precedence and post-edit `projectbrain_sync_graphify` sync.

---

## 5. Available `/pb-*` Commands & Workflows
Available across CodeVista ([`.codevista/commands/`](./.codevista/commands/)), Antigravity ([`.agents/workflows/`](./.agents/workflows/)), Claude Code ([`.claude/commands/`](./.claude/commands/)), and Cursor ([`.cursor/commands/`](./.cursor/commands/)):

### Lean ODC Core Commands (Role-Safe, Local-LLM-Optimized)
| Command | Purpose | Primary Skill (`+ sub/*.md`) |
|---|---|---|
| `/pb-investigate` | UC1 — Bug/source investigation, call flow, blast radius, M8 pitfalls & specs | `pb-investigate` |
| `/pb-code-and-test` | UC2 — Grounded minimal coding & structured test case matrix (11-group taxonomy, rules, RTM) | `pb-code-and-test` |
| `/pb-review-r1` | UC3 — Round-1 diff review: logic, edge cases, cross-source drift, pitfalls & missing tests | `pb-review-r1` |
| `/pb-estimate` | UC4 — Technical analysis doc & evidence-based PERT effort estimate | `pb-estimate` |

### Full Multi-Source Pipeline Commands
| Command | Purpose | Primary Skill(s) (`+ sub/*.md`) |
|---|---|---|
| `/pb-bootstrap` | *(Admin/Tech Lead only)* Zero-touch workspace discovery & ProjectBrain hub setup | Hub MCP Playbook |
| `/pb-orchestrate` | Master multi-source pipeline (`Spec -> Plan -> Build -> Test -> Review -> Security -> Sync`) | `multi-agent-orchestrator` |
| `/pb-create-agent` | Dynamically instantiate a role agent from any `SKILL.md` + `sub/*.md` + ProjectBrain context | Any `.agents/skills/<skill>` |
| `/pb-create-sub-skill` | Add/update project overrides in `.agents/skills/<skill>/sub/<topic>.md` | Target `<skill>/sub/*.md` |
| `/pb-spec` | Produce `docs/specs/{feature_id}.spec.md` with cross-source contract impact | `spec-driven-development` |
| `/pb-plan` | Produce `docs/plans/{feature_id}.plan.md` with disjoint-file Task DAG | `planning-and-task-breakdown`, `api-and-interface-design` |
| `/pb-build` | Implement disjoint sub-source edits + delta Graphify sync | `incremental-implementation`, `frontend-ui-engineering`, `api-and-interface-design` |
| `/pb-test` | Author & run spec-driven tests -> `docs/reports/test_report.json` | `test-driven-development`, `debugging-and-error-recovery` |
| `/pb-review` | 5-axis + cross-source drift review -> `docs/reviews/review_signoff.md` | `code-review-and-quality`, `doubt-driven-development` |
| `/pb-security` | OWASP, auth/RBAC, secret & trust-boundary audit -> `docs/security/security_audit.md` | `security-and-hardening` |
| `/pb-sync` | Delta-sync modified sub-sources, shared docs & cross-source links | `documentation-and-adrs`, `git-workflow-and-versioning` |
