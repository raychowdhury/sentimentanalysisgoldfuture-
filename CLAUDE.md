## Agent skills

### Issue tracker

GitHub Issues in `raychowdhury/sentimentanalysisgoldfuture-` via the `gh` CLI. See `docs/agents/issue-tracker.md`.

### Triage labels

Five canonical roles, default names (`needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`). See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: `CONTEXT.md` + `docs/adr/` at repo root (lazy-created by `/grill-with-docs`). See `docs/agents/domain.md`.

### Code style: ponytail

Lazy senior dev mode — climb the ladder in `AGENTS.md` before writing code (reuse > stdlib > native > installed dep > one line > minimum viable). Claude Code loads the plugin from `.claude/settings.json`; other agents read `AGENTS.md` directly. Commands: `/ponytail [lite|full|ultra|off]`, `/ponytail-review`, `/ponytail-audit`, `/ponytail-debt`.
