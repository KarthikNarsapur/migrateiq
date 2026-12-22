# Provenance

Vendored from https://github.com/nextlevelbuilder/ui-ux-pro-max-skill at commit 52f80ca
(MIT, see LICENSE), folder `.claude/skills/ui-ux-pro-max` only. The upstream `scripts/tests`
folder is not vendored. Audited 2026-12-21: Markdown guidance, CSV/JSON data and
standard-library Python scripts; no network calls, no hooks, no settings changes.

MigrateIQ rules win over this skill: its preview output links Google Fonts, which the web
CSP blocks, so use self-hosted or system fonts. Update only by re-vendoring a reviewed commit.

## Local changes

- `scripts/design_system.py`: the slug-shortening digest uses SHA-256 instead of SHA-1 (it is
  not a security use; changed so the repo's semgrep gate stays clean without a suppression).
