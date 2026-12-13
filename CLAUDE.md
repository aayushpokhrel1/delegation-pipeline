## graphify

This project has a knowledge graph at graphify-out/ with god nodes, community structure, and cross-file relationships.

Rules:
- For codebase questions, first run `graphify query "<question>"` when graphify-out/graph.json exists. Use `graphify path "<A>" "<B>"` for relationships and `graphify explain "<concept>"` for focused concepts. These return a scoped subgraph, usually much smaller than GRAPH_REPORT.md or raw grep output.
- If graphify-out/wiki/index.md exists, use it for broad navigation instead of raw source browsing.
- Read graphify-out/GRAPH_REPORT.md only for broad architecture review or when query/path/explain do not surface enough context.
- After modifying code, run `graphify update .` to keep the graph current (AST-only, no API cost).

## Where things are written down

| File | What it holds |
| --- | --- |
| `README.md` | What it is, the backends, how to install it, and the generated "Measured impact" block |
| `GETTING-STARTED.md` | The from-nothing setup path for a newcomer on Windows, written to be handed to someone who has only Claude Code. Deliberately opinionated (deepseek alone as the recommended setup, `free` as an optional extra for $0 mechanical edits you will check, openrouter only for someone who will not pay) and deliberately short; everything exhaustive stays in the README |
| `MODELS.md` | Model shortlist per backend, for when you pin `--model`. Goes stale fast: check it against `delegate <backend> --list-models` rather than trusting it |
| `bench/README.md` | What the benchmark measures, how to run it, and what its ratio does **not** prove |
| `bench/RESULTS.md` | The last benchmark run. `REVIEW_RATIO` in `delegate.py` is derived from it, and a test asserts they agree, so it is generated, never hand-edited |
| `skills/*/SKILL.md`, `commands/*.md` | What Claude is told about delegating. These ship as the plugin, so editing one changes behaviour in every project |
| `PRIVACY.md` | What leaves the machine and where it goes. The directory listing's `privacyPolicyUrl` points here, so a reviewer reads it. It duplicates the README's "What this sends, and where" table on purpose; **change both or neither**, since the endpoint list is the part that rots |
| `.claude-plugin/plugin.json` | The manifest, plus the directory listing fields (`icon`, `documentationUrl`, `supportUrl`, `privacyPolicyUrl`). `version` is the cache key: bump it or nobody receives the change |
| `hooks/hooks.json`, `scripts/ensure_launcher.py`, `scripts/advise_hook.py` | Why a plugin-only install works. The SessionStart hook writes `~/.claude/bin/delegate` pointing at the plugin's own copy, and deliberately leaves a launcher alone when it points at a checkout that still exists. The UserPromptSubmit hook prints the `delegate advise` line once per session, at the first prompt, and stays silent when the session already runs the advice, unless the repo has no `## Phase` line: then it always prints, asking Claude to propose one and wait for a yes |
| `directory-plugin/`, `scripts/build_directory_plugin.py` | The instructions-only copy submitted to the Claude plugin directory, which refuses hooks, `allowed-tools` and scripts from unverified orgs. **Generated** from `skills/` and `commands/`: never edit it, rebuild it. A test fails when it is stale |
| `.github/workflows/ci.yml` | Runs `python test_delegate.py` and `python test_advise.py` (the advisor engine's checks) on Linux and Windows, Python 3.8 (the floor the README and installers claim) and 3.14. The invariants above (`REVIEW_RATIO` vs `bench/RESULTS.md`, `directory-plugin/` freshness) live in `test_delegate.py`, so there is no other verify step |
| `HANDOVER.md` | Current state and what is next, nothing durable. See the note below |
| `CLAUDE.md` | This file |

**The skills and commands are instructions, not documentation.** A stale one does not break,
it quietly steers every session, so they are the first thing to correct when behaviour
changes, and `scripts/post-commit-refresh-plugin.sh` reinstalls the plugin when they do.

`HANDOVER.md` holds **current state only** - where things stand, what is half-done, what is
next. Before adding a line to it, ask: will this still be true in a month? If yes it belongs in
one of the docs above, or in the vault. It is tracked so a new session picks it up, which also
means a stale line in it is visible in a diff; prune it as you go rather than appending.

## When Aayush says "update"

"Update the docs", "update everything", or just "update" means **all of it, in this turn**:

1. **The knowledge vault** - `C:\Users\aayus\Documents\Knowledge-Vault\Projects\Delegation-Pipeline\`
   (the path is per-machine). Add what this session learned that is worth keeping: a
   decision and its WHY, a non-obvious gotcha or fix, a research finding, a cross-project
   learning. This is the part that gets forgotten, and it is the part that compounds.
2. **Every doc in this repo**, not only the one already open.

**Note content must never appear on the command line.** The Bash tool re-quotes a wrapper, so
backticks and apostrophes inside a note get executed or break the command. Write the note to a
file first, then append it with the installed tool, which takes paths only and needs no WSL:

```
python ~/.claude/bin/vault-note.py Delegation-Pipeline <tmp>/note.md
```

**Updating docs means making them TRUE, not just appending what shipped.** Correct or strike a
stale claim where it sits rather than adding a newer entry underneath it, because the next reader
may hit the old one first. Cross-check every number against reality instead of trusting the file.

## Where knowledge goes

A lesson has exactly one home, chosen by how far it reaches:

- **A rule about specific code goes in a comment AT that code.** The most reliable form there is:
  you cannot edit the function without reading the warning above it.
- **A lesson that generalises goes in the vault**, phrased so it is useful on a different
  project, with this one as the example.
- **A dated narrative of what you did today goes in `git log`.** It is already there, in detail.

Keep any one lesson in a single place. Two copies drift, and the drift causes wrong work later.
