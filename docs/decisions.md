# Decisions log

Each autonomous decision is recorded here: date, decision, Well-Architected pillar, reason.

| Date | Decision | Pillar | Reason |
|------|----------|--------|--------|
| 2026-12-17 | Ship through `scripts/ship.sh` only; direct `git push`, `gh pr create`, `gh pr merge` and `gh api` are denied. | Security, Operational Excellence | Single audited path for push and merge; protected paths (`infra/bootstrap/`, `.github/`, `.claude/`, `CLAUDE.md`, `scripts/ship.sh`) always need a human merge. |
| 2026-12-17 | Moved `gh api` from deny to allow in `.claude/settings.json`, at the owner's explicit instruction. | Operational Excellence (security trade-off accepted by owner) | Cloud sessions block `gh pr` (GraphQL), so `gh api` REST is the only way to open PRs there. Side effect: a session can now also call write endpoints (including merge) through `gh api`; the protected-path merge rule is therefore policy, not enforced. |
