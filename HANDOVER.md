# Handover

**Current state only.** Before adding a line here, ask whether it will still be true in a
month. If yes it belongs in `README.md`, `MODELS.md`, `bench/README.md`, a comment at the
code, or the vault, per `CLAUDE.md`. Do not grow this into a narrative: `git log` already
holds what was done, in more detail.

## Where things stand (2026-12-12)

- `master` is level with `origin/master` at the merge of PR #3, and CI is green on all four
  jobs (Linux and Windows, Python 3.8 and 3.14): `test_delegate.py` 58 checks, `test_advise.py`
  31 checks.
- Plugin version `0.4.1`, for both the full plugin and `directory-plugin/`. The installed
  plugin on this machine was refreshed from this checkout; a Claude Code restart applies it.
- The directory **refused** `0.3.9` (unverified org: no hooks, no `allowed-tools` beyond
  Read/Grep/Glob/LS, no scripts). There is no application for Verified status. The
  `directory-plugin/` subfolder (instructions only, generated) was submitted as a new
  submission at `bb2fbfa`, Claude Code only, and is **in review** as of 2026-11-24; the old
  repo-root submission was withdrawn.
  Installing from the repo (`claude plugin marketplace add aayushpokhrel1/delegation-pipeline`)
  does not depend on the directory and works now.
- `deepseek` is the default backend (shipped default and this machine's
  `~/.claude/delegate.config.json`, backup at `delegate.config.json.bak-before-deepseek-default`).
  `free` is opt-in; its `free.model` is still `mistral/codestral-latest`.
- The ledger holds 342 rows, 233 successful, newest 2026-12-12.
- OmniRoute was last checked 2026-11-08: `cerebras` `isActive: false`, global and
  per-connection `proxyEnabled: true`.

## Next

- The advise hook's history scan exceeds its 2.5 s budget on a large project, so the line
  ships without evidence there. A per-file parse cache in `advise.py` would fix it.
- The directory submission's status was last known 2026-11-24 (in review).
