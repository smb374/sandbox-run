## Agent skills

### Issue tracker

GitHub Issues in smb374/sandbox-run, through the `gh` CLI. See `docs/agents/issue-tracker.md`.

### Issue types

Each issue has one `type:*` label and a matching title prefix: `[Epic]`, `[Bug]`, `[Feature]`, `[Task]`, `[Ticket]`. Wayfinder child issues have no `type:*` label and use `[WF]`. See `docs/agents/issue-types.md`.

### Triage labels

Default labels: `needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: `GLOSSARY.md` and `docs/adr/` at the repo root. See `docs/agents/domain.md`.

### Commits

Conventional Commits with an issue footer (`Refs: #N`, `Fixes #N`). See `CONTRIBUTING.md`.
