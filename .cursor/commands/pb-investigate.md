---
description: Investigate a bug or source code path, trace call flow and cross-source impact radius, and surface past pitfalls and specs
---

Load `.agents/skills/pb-investigate/SKILL.md` (plus any `.agents/skills/pb-investigate/sub/*.md` overrides excluding `README.md`) and investigate:

$ARGUMENTS

Follow the skill steps in order using only role-safe ProjectBrain MCP tools. Return the 4-section report:
1. Root Cause / Call Flow (`file:line`)
2. Blast Radius & Affected Services/Files
3. Past Pitfalls & Relevant Specs
4. Affected Tests & Safe Fix Plan
