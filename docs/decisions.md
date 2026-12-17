# Decisions log

Each autonomous decision is recorded here: date, decision, Well-Architected pillar, reason.

| Date | Decision | Pillar | Reason |
|------|----------|--------|--------|
| 2026-12-17 | Ship through `scripts/ship.sh` only; direct `git push`, `gh pr create`, `gh pr merge` and `gh api` are denied. | Security, Operational Excellence | Single audited path for push and merge; protected paths (`infra/bootstrap/`, `.github/`, `.claude/`, `CLAUDE.md`, `scripts/ship.sh`) always need a human merge. |
