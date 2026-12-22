---
description: Produce a technical analysis doc and evidence-based PERT effort estimate grounded in ProjectBrain sources, impact, DB topology, and pitfalls
---

Load `.agents/skills/pb-estimate/SKILL.md` (plus any `.agents/skills/pb-estimate/sub/*.md` overrides excluding `README.md`) and analyze/estimate:

$ARGUMENTS

Ground every WBS line in real repos, files, APIs, DB topology (if authorized), and M8 pitfalls. Return:
1. Technical Scope & Affected Components
2. Architecture & Data Flow Changes
3. WBS Effort Estimate Table (`Layer | Task | O | M | P | PERT | Evidence / Target`)
4. Assumptions, Dependencies & Risk Buffer
