---
description: Run Round-1 code review from git diff checking logic, edge cases, cross-source impact, learned rules, M8 pitfalls, and missing tests
---

Load `.agents/skills/pb-review-r1/SKILL.md` (plus any `.agents/skills/pb-review-r1/sub/*.md` overrides excluding `README.md`) and review:

$ARGUMENTS

Start from the real `git diff` (never guess unseen code), cross-check impact, rules, pitfalls, and specs, and return:
1. Verdict (`APPROVE` | `APPROVE_WITH_NITS` | `REQUEST_CHANGES`)
2. Severity-ranked Findings Table (`P0/P1/P2`, exact `file:line`, Concrete Fix)
3. Cross-Source & Pitfall Check
4. Missing Tests
