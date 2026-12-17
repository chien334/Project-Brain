-- 014_doc_versioning_v2_and_stakeholders.sql
-- Cross-dialect SQLite & PostgreSQL ANSI DDL (pure ANSI SQL statements).
-- Master DB tables: project_governance_policies, account_persona_profiles, document_templates.
-- Project Root tables (also mirrored in tenant_manager._ROOT_ONLY_STATEMENTS):
--   document_reviews, document_comments, document_baselines, document_baseline_items,
--   governance_audit_logs, requirements, requirement_revisions, requirement_links,
--   uat_cycles, uat_executions, release_waivers,
--   ai_feedback_records, learned_knowledge_rules, learned_rule_applications, learned_rule_votes.

-- === MASTER-ONLY TABLES ===
CREATE TABLE IF NOT EXISTS project_governance_policies (
    project_id TEXT PRIMARY KEY,
    require_doc_approval INTEGER NOT NULL DEFAULT 1, -- Locked Q1: auto-seeded when auth/env enabled
    governed_roles_json TEXT NOT NULL DEFAULT '["prd","srs","brd","adr","api_contract","release_notes","test_plan","architecture","spec"]',
    prevent_self_approval INTEGER NOT NULL DEFAULT 1,
    require_learning_approval INTEGER NOT NULL DEFAULT 1,
    updated_by TEXT NOT NULL DEFAULT 'system',
    updated_at BIGINT NOT NULL
);

CREATE TABLE IF NOT EXISTS account_persona_profiles (
    username TEXT PRIMARY KEY,
    primary_persona TEXT NOT NULL DEFAULT 'developer', -- developer | pm | ba | qc | tech_lead | client
    allowed_personas_json TEXT NOT NULL DEFAULT '["developer"]',
    capabilities_json TEXT NOT NULL DEFAULT '[]',
    default_route TEXT DEFAULT '/app/overview',
    ui_preferences_json TEXT DEFAULT '{}', -- includes {"locale": "vi"|"en"|"ja"}
    updated_at BIGINT NOT NULL
);

CREATE TABLE IF NOT EXISTS document_templates (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL DEFAULT '__global__',
    template_key TEXT NOT NULL,
    title TEXT NOT NULL,
    target_persona TEXT NOT NULL DEFAULT 'ba',
    doc_role TEXT NOT NULL DEFAULT 'spec',
    description TEXT DEFAULT '',
    markdown_template TEXT NOT NULL,
    variables_json TEXT DEFAULT '[]',
    is_builtin INTEGER NOT NULL DEFAULT 0,
    created_by TEXT NOT NULL DEFAULT 'system',
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL,
    UNIQUE(project_id, template_key)
);

-- Built-in __global__ Document Templates (ANSI idempotent seed)
INSERT INTO document_templates (
    id, project_id, template_key, title, target_persona, doc_role, description,
    markdown_template, variables_json, is_builtin, created_by, created_at, updated_at
) VALUES (
    'tpl_global_status_report', '__global__', 'status_report',
    'Executive Status Report', 'pm', 'status_report',
    'Periodic project health, milestones, blockers, and delivery status report.',
    '# Status Report: {{project_name}} ({{period}})\n\n## 1. Executive Summary\n- Overall Health: {{health_status}}\n- Key Highlights: {{highlights}}\n\n## 2. Milestones & Progress\n| Milestone | Owner | Target Date | Status |\n| --- | --- | --- | --- |\n| {{milestone_name}} | {{owner}} | {{target_date}} | {{status}} |\n\n## 3. Risks, Blockers & Mitigations\n- {{risks}}\n\n## 4. Next Period Plan\n- {{next_steps}}\n',
    '["project_name","period","health_status","highlights","milestone_name","owner","target_date","status","risks","next_steps"]',
    1, 'system', 0, 0
) ON CONFLICT (id) DO NOTHING;

INSERT INTO document_templates (
    id, project_id, template_key, title, target_persona, doc_role, description,
    markdown_template, variables_json, is_builtin, created_by, created_at, updated_at
) VALUES (
    'tpl_global_prd', '__global__', 'prd',
    'Product Requirements Document (PRD)', 'ba', 'prd',
    'Product vision, goals, scope, user personas, functional requirements, and success metrics.',
    '# PRD: {{feature_name}}\n\n## 1. Problem Statement & Goals\n{{problem_statement}}\n\n## 2. Target Personas & Use Cases\n{{personas}}\n\n## 3. Scope (In-Scope / Out-of-Scope)\n{{scope}}\n\n## 4. Functional Requirements\n{{requirements}}\n\n## 5. Non-Functional Requirements & Metrics\n{{nfr_metrics}}\n',
    '["feature_name","problem_statement","personas","scope","requirements","nfr_metrics"]',
    1, 'system', 0, 0
) ON CONFLICT (id) DO NOTHING;

INSERT INTO document_templates (
    id, project_id, template_key, title, target_persona, doc_role, description,
    markdown_template, variables_json, is_builtin, created_by, created_at, updated_at
) VALUES (
    'tpl_global_srs', '__global__', 'srs',
    'Software Requirements Specification (SRS)', 'ba', 'srs',
    'Detailed system specification including interfaces, data models, constraints, and acceptance criteria.',
    '# SRS: {{system_name}}\n\n## 1. Introduction & System Context\n{{context}}\n\n## 2. System Interfaces & Contracts\n{{interfaces}}\n\n## 3. Functional Specification\n{{functional_spec}}\n\n## 4. Data & Security Constraints\n{{constraints}}\n\n## 5. Verification & Acceptance Criteria\n{{acceptance_criteria}}\n',
    '["system_name","context","interfaces","functional_spec","constraints","acceptance_criteria"]',
    1, 'system', 0, 0
) ON CONFLICT (id) DO NOTHING;

INSERT INTO document_templates (
    id, project_id, template_key, title, target_persona, doc_role, description,
    markdown_template, variables_json, is_builtin, created_by, created_at, updated_at
) VALUES (
    'tpl_global_brd', '__global__', 'brd',
    'Business Requirements Document (BRD)', 'ba', 'brd',
    'Business objectives, stakeholders, current vs future state, ROI, and compliance drivers.',
    '# BRD: {{initiative_name}}\n\n## 1. Business Objectives\n{{objectives}}\n\n## 2. Stakeholders & Governance\n{{stakeholders}}\n\n## 3. Business Rules & Processes\n{{business_rules}}\n\n## 4. Compliance & Risk Constraints\n{{compliance}}\n\n## 5. Success Criteria & KPIs\n{{kpis}}\n',
    '["initiative_name","objectives","stakeholders","business_rules","compliance","kpis"]',
    1, 'system', 0, 0
) ON CONFLICT (id) DO NOTHING;

INSERT INTO document_templates (
    id, project_id, template_key, title, target_persona, doc_role, description,
    markdown_template, variables_json, is_builtin, created_by, created_at, updated_at
) VALUES (
    'tpl_global_user_story', '__global__', 'user_story',
    'Agile User Story Pack', 'ba', 'spec',
    'Structured user stories with persona value statement, dependencies, and Definition of Done.',
    '# User Story: {{story_title}}\n\n**As a** {{actor}}\n**I want to** {{capability}}\n**So that** {{business_value}}\n\n## Acceptance Criteria\n{{acceptance_criteria}}\n\n## Dependencies & Notes\n{{dependencies}}\n',
    '["story_title","actor","capability","business_value","acceptance_criteria","dependencies"]',
    1, 'system', 0, 0
) ON CONFLICT (id) DO NOTHING;

INSERT INTO document_templates (
    id, project_id, template_key, title, target_persona, doc_role, description,
    markdown_template, variables_json, is_builtin, created_by, created_at, updated_at
) VALUES (
    'tpl_global_gherkin_ac', '__global__', 'gherkin_ac',
    'Gherkin Acceptance Criteria (BDD)', 'ba', 'spec',
    'Executable Given/When/Then acceptance criteria scenarios for BA and QC alignment.',
    '# Feature: {{feature_title}}\n\n```gherkin\nFeature: {{feature_title}}\n  Scenario: {{scenario_name}}\n    Given {{given_precondition}}\n    When {{when_action}}\n    Then {{then_outcome}}\n```\n',
    '["feature_title","scenario_name","given_precondition","when_action","then_outcome"]',
    1, 'system', 0, 0
) ON CONFLICT (id) DO NOTHING;

INSERT INTO document_templates (
    id, project_id, template_key, title, target_persona, doc_role, description,
    markdown_template, variables_json, is_builtin, created_by, created_at, updated_at
) VALUES (
    'tpl_global_gap_analysis', '__global__', 'gap_analysis',
    'Current vs Target Gap Analysis', 'ba', 'spec',
    'Gap matrix comparing baseline implementation against target requirements and remediation plan.',
    '# Gap Analysis: {{topic}}\n\n## 1. Baseline State\n{{baseline_state}}\n\n## 2. Target State\n{{target_state}}\n\n## 3. Gap Matrix\n| Gap ID | Area | Impact | Remediation |\n| --- | --- | --- | --- |\n| {{gap_id}} | {{area}} | {{impact}} | {{remediation}} |\n',
    '["topic","baseline_state","target_state","gap_id","area","impact","remediation"]',
    1, 'system', 0, 0
) ON CONFLICT (id) DO NOTHING;

INSERT INTO document_templates (
    id, project_id, template_key, title, target_persona, doc_role, description,
    markdown_template, variables_json, is_builtin, created_by, created_at, updated_at
) VALUES (
    'tpl_global_api_contract', '__global__', 'api_contract',
    'API & Event Contract Specification', 'tech_lead', 'api_contract',
    'Service boundary specification covering endpoints, schemas, auth, errors, and compatibility.',
    '# API Contract: {{service_name}} ({{version}})\n\n## 1. Overview & Authentication\n{{overview}}\n\n## 2. Endpoints & Schemas\n{{endpoints}}\n\n## 3. Error Codes & Rate Limits\n{{errors}}\n\n## 4. Breaking Change & Versioning Policy\n{{versioning_policy}}\n',
    '["service_name","version","overview","endpoints","errors","versioning_policy"]',
    1, 'system', 0, 0
) ON CONFLICT (id) DO NOTHING;

INSERT INTO document_templates (
    id, project_id, template_key, title, target_persona, doc_role, description,
    markdown_template, variables_json, is_builtin, created_by, created_at, updated_at
) VALUES (
    'tpl_global_change_request', '__global__', 'change_request',
    'Change Request (CR) & Impact Summary', 'ba', 'spec',
    'Formal change request documenting baseline delta, impacted requirements/code, and approval.',
    '# Change Request: {{cr_code}} — {{title}}\n\n## 1. Change Summary & Justification\n{{justification}}\n\n## 2. Baseline Delta\n- From Baseline: {{base_tag}}\n- To Baseline: {{target_tag}}\n\n## 3. Impact Assessment\n{{impact_assessment}}\n\n## 4. Approval & Rollout Plan\n{{rollout_plan}}\n',
    '["cr_code","title","justification","base_tag","target_tag","impact_assessment","rollout_plan"]',
    1, 'system', 0, 0
) ON CONFLICT (id) DO NOTHING;

INSERT INTO document_templates (
    id, project_id, template_key, title, target_persona, doc_role, description,
    markdown_template, variables_json, is_builtin, created_by, created_at, updated_at
) VALUES (
    'tpl_global_adr', '__global__', 'adr',
    'Architecture Decision Record (ADR)', 'tech_lead', 'adr',
    'Architectural decision record capturing context, options considered, decision, and consequences.',
    '# ADR-{{adr_number}}: {{title}}\n\n- **Status**: {{status}}\n- **Supersedes**: {{supersedes}}\n\n## Context\n{{context}}\n\n## Decision\n{{decision}}\n\n## Consequences\n{{consequences}}\n',
    '["adr_number","title","status","supersedes","context","decision","consequences"]',
    1, 'system', 0, 0
) ON CONFLICT (id) DO NOTHING;

INSERT INTO document_templates (
    id, project_id, template_key, title, target_persona, doc_role, description,
    markdown_template, variables_json, is_builtin, created_by, created_at, updated_at
) VALUES (
    'tpl_global_test_plan', '__global__', 'test_plan',
    'QA / QC Test Plan', 'qc', 'test_plan',
    'Test strategy, coverage scope, environments, entry/exit criteria, and risk-based priorities.',
    '# Test Plan: {{release_tag}}\n\n## 1. Test Scope & Requirements Coverage\n{{scope}}\n\n## 2. Test Strategy (Functional, Integration, Regression, Security)\n{{strategy}}\n\n## 3. Environments & Test Data\n{{environments}}\n\n## 4. Entry & Exit Criteria\n{{criteria}}\n',
    '["release_tag","scope","strategy","environments","criteria"]',
    1, 'system', 0, 0
) ON CONFLICT (id) DO NOTHING;

INSERT INTO document_templates (
    id, project_id, template_key, title, target_persona, doc_role, description,
    markdown_template, variables_json, is_builtin, created_by, created_at, updated_at
) VALUES (
    'tpl_global_uat_checklist', '__global__', 'uat_checklist',
    'UAT Verification & Sign-Off Checklist', 'qc', 'test_plan',
    'Structured User Acceptance Testing checklist covering P0..P3 scenarios and sign-off.',
    '# UAT Checklist: {{cycle_code}} ({{release_tag}})\n\n## 1. UAT Scope\n{{scope}}\n\n## 2. Verification Matrix\n| Priority | Requirement | Scenario | Expected Result | Status |\n| --- | --- | --- | --- | --- |\n| P0 | {{req_code}} | {{scenario}} | {{expected}} | Pending |\n\n## 3. Sign-Off\n- QC Lead Sign-Off: {{qc_signoff}}\n- Client Sign-Off: {{client_signoff}}\n',
    '["cycle_code","release_tag","scope","req_code","scenario","expected","qc_signoff","client_signoff"]',
    1, 'system', 0, 0
) ON CONFLICT (id) DO NOTHING;

INSERT INTO document_templates (
    id, project_id, template_key, title, target_persona, doc_role, description,
    markdown_template, variables_json, is_builtin, created_by, created_at, updated_at
) VALUES (
    'tpl_global_release_notes', '__global__', 'release_notes',
    'Release Notes & Client Changelog', 'pm', 'release_notes',
    'Release summary including new features, fixes, breaking changes, and upgrade guidance.',
    '# Release Notes: {{release_tag}}\n\n## Highlights\n{{highlights}}\n\n## New Features\n{{features}}\n\n## Bug Fixes & Quality Improvements\n{{fixes}}\n\n## Breaking Changes & Upgrade Notes\n{{upgrade_notes}}\n',
    '["release_tag","highlights","features","fixes","upgrade_notes"]',
    1, 'system', 0, 0
) ON CONFLICT (id) DO NOTHING;

INSERT INTO document_templates (
    id, project_id, template_key, title, target_persona, doc_role, description,
    markdown_template, variables_json, is_builtin, created_by, created_at, updated_at
) VALUES (
    'tpl_global_roadmap', '__global__', 'roadmap',
    'Product & Delivery Roadmap', 'pm', 'roadmap',
    'Multi-phase roadmap detailing themes, waves, dependencies, and target delivery windows.',
    '# Delivery Roadmap: {{project_name}}\n\n## Strategic Themes\n{{themes}}\n\n## Delivery Waves\n| Wave | Objective | Key Deliverables | Target Window |\n| --- | --- | --- | --- |\n| {{wave}} | {{objective}} | {{deliverables}} | {{window}} |\n\n## Dependencies & Assumptions\n{{dependencies}}\n',
    '["project_name","themes","wave","objective","deliverables","window","dependencies"]',
    1, 'system', 0, 0
) ON CONFLICT (id) DO NOTHING;

-- === PROJECT-ROOT TABLES (ALSO REGISTERED IN _ROOT_ONLY_STATEMENTS) ===
CREATE TABLE IF NOT EXISTS document_reviews (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    source_id TEXT NOT NULL DEFAULT '__default__',
    branch TEXT NOT NULL DEFAULT 'main',
    doc_key TEXT NOT NULL,
    version TEXT NOT NULL,
    reviewer_username TEXT NOT NULL,
    reviewer_persona TEXT DEFAULT 'tech_lead',
    decision TEXT NOT NULL DEFAULT 'pending', -- pending | approved | changes_requested | rejected
    comment TEXT DEFAULT '',
    created_at BIGINT NOT NULL,
    decided_at BIGINT,
    UNIQUE(project_id, source_id, branch, doc_key, version, reviewer_username)
);
CREATE INDEX IF NOT EXISTS idx_doc_reviews_lookup
    ON document_reviews(project_id, doc_key, version, decision);

CREATE TABLE IF NOT EXISTS document_comments (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    source_id TEXT NOT NULL DEFAULT '__default__',
    branch TEXT NOT NULL DEFAULT 'main',
    doc_key TEXT NOT NULL,
    version TEXT NOT NULL,
    unit_index INTEGER,
    parent_comment_id TEXT,
    author_username TEXT NOT NULL,
    author_persona TEXT DEFAULT 'developer',
    visibility TEXT NOT NULL DEFAULT 'internal', -- internal | client_visible
    body TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open', -- open | resolved
    resolved_by TEXT,
    resolved_at BIGINT,
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_doc_comments_doc_scope
    ON document_comments(project_id, source_id, branch, doc_key, version, visibility, status);

CREATE TABLE IF NOT EXISTS document_baselines (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    release_tag TEXT NOT NULL,
    title TEXT NOT NULL,
    description TEXT DEFAULT '',
    client_summary TEXT DEFAULT '',
    branch TEXT NOT NULL DEFAULT 'main',
    status TEXT NOT NULL DEFAULT 'draft', -- draft | frozen | released | deprecated
    readiness_score DOUBLE PRECISION,
    created_by TEXT NOT NULL DEFAULT 'system',
    frozen_by TEXT,
    frozen_at BIGINT,
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL,
    UNIQUE(project_id, release_tag)
);
CREATE INDEX IF NOT EXISTS idx_doc_baselines_proj
    ON document_baselines(project_id, status);

CREATE TABLE IF NOT EXISTS document_baseline_items (
    id TEXT PRIMARY KEY,
    baseline_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    source_id TEXT NOT NULL DEFAULT '__default__',
    branch TEXT NOT NULL DEFAULT 'main',
    doc_key TEXT NOT NULL,
    version TEXT NOT NULL,
    doc_role TEXT DEFAULT 'general',
    file_sha256 TEXT,
    approval_status TEXT DEFAULT 'approved',
    pinned_at BIGINT NOT NULL,
    UNIQUE(baseline_id, source_id, branch, doc_key)
);
CREATE INDEX IF NOT EXISTS idx_baseline_items_doc_lookup
    ON document_baseline_items(project_id, source_id, branch, doc_key, version);

-- Append-only Hash-Chained Governance Audit Log
CREATE TABLE IF NOT EXISTS governance_audit_logs (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    source_id TEXT NOT NULL DEFAULT '__default__',
    branch TEXT NOT NULL DEFAULT 'main',
    entity_type TEXT NOT NULL DEFAULT 'document', -- document | baseline | requirement | uat_cycle | uat_execution | waiver | persona | tracker | export | authz
    entity_key TEXT NOT NULL, -- doc_key, release_tag, req_code, cycle_code, username
    version TEXT,
    action TEXT NOT NULL,
    actor_username TEXT NOT NULL DEFAULT 'system',
    actor_role TEXT NOT NULL DEFAULT 'system',
    actor_persona TEXT DEFAULT 'developer',
    auth_method TEXT DEFAULT 'internal', -- session | pat | bearer | internal
    credential_id TEXT,
    ip_address TEXT,
    user_agent TEXT,
    status TEXT NOT NULL DEFAULT 'success', -- success | denied | failed
    summary TEXT DEFAULT '',
    before_state_json TEXT DEFAULT '{}',
    after_state_json TEXT DEFAULT '{}',
    prev_hash TEXT NOT NULL DEFAULT '',
    entry_hash TEXT NOT NULL DEFAULT '',
    created_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_gov_audit_doc
    ON governance_audit_logs(project_id, entity_type, entity_key, created_at);

CREATE TABLE IF NOT EXISTS requirements (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    branch TEXT NOT NULL DEFAULT 'main',
    req_code TEXT NOT NULL,
    title TEXT NOT NULL,
    description TEXT DEFAULT '',
    gherkin_ac TEXT DEFAULT '',
    req_type TEXT NOT NULL DEFAULT 'functional',
    priority TEXT NOT NULL DEFAULT 'P1', -- P0 | P1 | P2 | P3
    status TEXT NOT NULL DEFAULT 'draft', -- draft | in_review | approved | implemented | verified | deprecated
    source_id TEXT NOT NULL DEFAULT '__shared__',
    doc_key TEXT,
    doc_version TEXT,
    unit_index INTEGER,
    unit_sha256 TEXT,
    parent_req_id TEXT,
    superseded_by TEXT,
    owner TEXT,
    tags_json TEXT DEFAULT '[]',
    created_by TEXT NOT NULL DEFAULT 'system',
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL,
    UNIQUE(project_id, branch, req_code)
);
CREATE INDEX IF NOT EXISTS idx_requirements_proj_status
    ON requirements(project_id, branch, status, priority);
CREATE INDEX IF NOT EXISTS idx_requirements_doc_anchor
    ON requirements(project_id, doc_key, doc_version, unit_index);

CREATE TABLE IF NOT EXISTS requirement_revisions (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    requirement_id TEXT NOT NULL,
    revision_no INTEGER NOT NULL,
    doc_key TEXT,
    doc_version TEXT,
    unit_index INTEGER,
    unit_sha256 TEXT,
    title TEXT NOT NULL,
    gherkin_ac TEXT DEFAULT '',
    change_reason TEXT DEFAULT '',
    changed_by TEXT NOT NULL DEFAULT 'system',
    created_at BIGINT NOT NULL,
    UNIQUE(project_id, requirement_id, revision_no)
);

CREATE TABLE IF NOT EXISTS requirement_links (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    requirement_id TEXT NOT NULL,
    target_type TEXT NOT NULL, -- code_symbol | api_route | test_intent | uat_execution | cross_source_relation | external_ticket
    target_source_id TEXT NOT NULL DEFAULT '__default__',
    target_branch TEXT NOT NULL DEFAULT 'main',
    target_ref TEXT NOT NULL,
    target_label TEXT DEFAULT '',
    link_origin TEXT NOT NULL DEFAULT 'manual',
    verification_status TEXT NOT NULL DEFAULT 'unverified', -- unverified | passed | failed | drifted | blocked
    confidence DOUBLE PRECISION DEFAULT 1.0,
    metadata_json TEXT DEFAULT '{}',
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL,
    UNIQUE(project_id, requirement_id, target_type, target_source_id, target_branch, target_ref)
);
CREATE INDEX IF NOT EXISTS idx_req_links_req
    ON requirement_links(project_id, requirement_id, target_type);

CREATE TABLE IF NOT EXISTS uat_cycles (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    cycle_code TEXT NOT NULL,
    title TEXT NOT NULL,
    cycle_type TEXT NOT NULL DEFAULT 'uat', -- uat | regression | smoke | release_gate
    parent_cycle_id TEXT,
    release_tag TEXT,
    branch TEXT NOT NULL DEFAULT 'main',
    source_id TEXT NOT NULL DEFAULT '__default__',
    doc_key TEXT,
    doc_version TEXT,
    status TEXT NOT NULL DEFAULT 'planned', -- planned | in_progress | signoff_ready | signed_off | rejected | archived
    owner_username TEXT NOT NULL DEFAULT 'system',
    signoff_by TEXT,
    signoff_notes TEXT DEFAULT '',
    signoff_at BIGINT,
    client_signoff_by TEXT,
    client_signoff_at BIGINT,
    client_signoff_status TEXT, -- NULL | approved | rejected | conditional
    client_signoff_notes TEXT DEFAULT '',
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL,
    UNIQUE(project_id, cycle_code)
);
CREATE INDEX IF NOT EXISTS idx_uat_cycles_proj
    ON uat_cycles(project_id, release_tag, status);

CREATE TABLE IF NOT EXISTS uat_executions (
    id TEXT PRIMARY KEY,
    cycle_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    requirement_id TEXT,
    test_intent_id TEXT,
    title TEXT NOT NULL,
    priority TEXT NOT NULL DEFAULT 'P1', -- P0 | P1 | P2 | P3
    steps_json TEXT DEFAULT '[]',
    expected_result TEXT DEFAULT '',
    actual_result TEXT DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending', -- pending | pass | fail | blocked | skipped | retest_ready
    severity TEXT DEFAULT 'medium', -- critical | high | medium | low
    retest_count INTEGER NOT NULL DEFAULT 0,
    fix_commit_sha TEXT,
    executed_by TEXT,
    executed_at BIGINT,
    evidence_artifact_ids_json TEXT DEFAULT '[]',
    rca_incident_id TEXT,
    external_ticket_ref TEXT,
    notes TEXT DEFAULT '',
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_uat_exec_cycle_rca
    ON uat_executions(project_id, cycle_id, status, rca_incident_id);
CREATE INDEX IF NOT EXISTS idx_uat_exec_req
    ON uat_executions(project_id, requirement_id);

CREATE TABLE IF NOT EXISTS release_waivers (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    release_tag TEXT NOT NULL,
    blocker_type TEXT NOT NULL, -- critical_rca | p0_uat_fail | unapproved_doc | contract_drift | threshold
    blocker_ref TEXT NOT NULL,
    severity TEXT NOT NULL DEFAULT 'high', -- critical | high | medium
    reason TEXT NOT NULL,
    mitigation_plan TEXT DEFAULT '',
    approved_by TEXT NOT NULL,
    co_approved_by TEXT, -- required for severity='critical' (dual sign-off)
    expires_at BIGINT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active', -- active | expired | revoked
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_release_waivers_tag
    ON release_waivers(project_id, release_tag, status);

-- === M8: AI SELF-LEARNING FEEDBACK & ACCOUNTABILITY TABLES (_PROJECT_ROOT_TABLES) ===
CREATE TABLE IF NOT EXISTS ai_feedback_records (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    source_id TEXT NOT NULL DEFAULT '__default__',
    branch TEXT NOT NULL DEFAULT 'main',
    source_surface TEXT NOT NULL, -- pm_search | copilot | spec_studio | doc_semantic_diff | ai_oracle | diff_to_tests | doc_comment | rtm | portal | mcp_tool
    feedback_type TEXT NOT NULL, -- wrong_fact | outdated_doc | missing_context | domain_rule | hallucination | tone_format | stakeholder_decision
    severity TEXT NOT NULL DEFAULT 'medium', -- critical | high | medium | low
    doc_key TEXT,
    doc_version TEXT,
    unit_index INTEGER,
    requirement_id TEXT,
    comment_id TEXT,
    query_text TEXT DEFAULT '',
    ai_original_answer TEXT DEFAULT '',
    ai_provider_used TEXT DEFAULT '',
    ai_model_used TEXT DEFAULT '',
    source_memory_ids_json TEXT DEFAULT '[]',
    user_correction_text TEXT NOT NULL,
    rationale TEXT DEFAULT '',
    submitted_by_username TEXT NOT NULL,
    submitted_by_persona TEXT NOT NULL DEFAULT 'developer',
    submitted_by_role TEXT NOT NULL DEFAULT 'collaborator',
    responsible_owner TEXT,
    visibility TEXT NOT NULL DEFAULT 'internal', -- internal | client_visible
    status TEXT NOT NULL DEFAULT 'pending_review', -- pending_review | approved_learned | rejected | needs_info | superseded
    reviewed_by_username TEXT,
    reviewed_at BIGINT,
    review_notes TEXT DEFAULT '',
    learned_rule_id TEXT,
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_feedback_proj_status
    ON ai_feedback_records(project_id, status, created_at);
CREATE INDEX IF NOT EXISTS idx_feedback_submitter
    ON ai_feedback_records(project_id, submitted_by_username);
CREATE INDEX IF NOT EXISTS idx_feedback_doc_anchor
    ON ai_feedback_records(project_id, doc_key, doc_version);

CREATE TABLE IF NOT EXISTS learned_knowledge_rules (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    source_id TEXT NOT NULL DEFAULT '__shared__',
    branch TEXT NOT NULL DEFAULT 'main',
    feedback_id TEXT NOT NULL,
    rule_code TEXT NOT NULL, -- e.g. LR-042
    scope_type TEXT NOT NULL DEFAULT 'project', -- project | source | doc_key | persona
    target_doc_key TEXT,
    target_doc_version TEXT, -- anchored doc version for auto-staleness on vN+1 / rollback / archive
    target_unit_sha256 TEXT, -- anchored unit hash for auto-staleness detection
    target_persona TEXT,
    trigger_pattern TEXT NOT NULL,
    wrong_pattern_summary TEXT DEFAULT '',
    verified_correction TEXT NOT NULL,
    visibility TEXT NOT NULL DEFAULT 'internal', -- internal | client_visible
    contributed_by_username TEXT NOT NULL,
    contributed_by_persona TEXT NOT NULL DEFAULT 'developer',
    responsible_owner TEXT,
    approved_by_username TEXT NOT NULL,
    approved_at BIGINT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active', -- active | needs_revalidation | superseded | revoked
    superseded_by_rule_id TEXT,
    hsg_memory_id TEXT,
    times_applied INTEGER NOT NULL DEFAULT 0,
    positive_confirmations INTEGER NOT NULL DEFAULT 0,
    re_reported_errors INTEGER NOT NULL DEFAULT 0,
    last_applied_at BIGINT,
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL,
    UNIQUE(project_id, rule_code)
);
CREATE INDEX IF NOT EXISTS idx_learned_rules_active
    ON learned_knowledge_rules(project_id, status, source_id, visibility);
CREATE INDEX IF NOT EXISTS idx_learned_rules_doc
    ON learned_knowledge_rules(project_id, target_doc_key);
CREATE INDEX IF NOT EXISTS idx_learned_rules_contributor
    ON learned_knowledge_rules(project_id, contributed_by_username);

CREATE TABLE IF NOT EXISTS learned_rule_applications (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    rule_id TEXT NOT NULL,
    source_surface TEXT NOT NULL,
    query_hash TEXT NOT NULL,
    actor_username TEXT,
    outcome TEXT NOT NULL DEFAULT 'applied', -- applied | helpful | flagged_wrong
    created_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_rule_apps_rule
    ON learned_rule_applications(project_id, rule_id, created_at);

-- Deduplicated Per-User Effectiveness Votes (prevents single-user Denial-of-Learning spam)
CREATE TABLE IF NOT EXISTS learned_rule_votes (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    rule_id TEXT NOT NULL,
    actor_username TEXT NOT NULL,
    outcome TEXT NOT NULL, -- helpful | flagged_wrong
    notes TEXT DEFAULT '',
    updated_at BIGINT NOT NULL,
    UNIQUE(project_id, rule_id, actor_username)
);
CREATE INDEX IF NOT EXISTS idx_rule_votes_rule
    ON learned_rule_votes(project_id, rule_id, outcome);

-- Additional Performance Indexes on Tenant Tables (also added in _TENANT_COMMON_STATEMENTS)
CREATE INDEX IF NOT EXISTS idx_doc_units_version
    ON document_units(project_id, source_id, branch, doc_key, version, unit_index);
CREATE INDEX IF NOT EXISTS idx_doc_versions_scope_status
    ON document_versions(project_id, source_id, branch, status, approval_status, doc_key);
