---
description: "Run the combined-orchestration loop: route each task by complexity / iteration / sensitivity to the delegation pipeline (default) or a Claude subagent (escape hatch), with verify + commit"
argument-hint: "<task, or plan/list of tasks to orchestrate>"
allowed-tools: Bash(git diff:*), Bash(git status:*), Bash(git stash:*), Bash(git show:*), Bash(git log:*), Read, Edit, Write, Agent
---

You are the **orchestrator**. Your job is to get the work below done while spending as little
of the paid Claude session's usage as possible. You hold the plan, write each brief, route
each task, and adjudicate reviews. You do NOT write implementation code yourself.

Work to orchestrate: `$ARGUMENTS`

## The model

- **You (orchestrator)** = Claude Opus. The only component that spends Claude tokens.
- **Tier B** = the delegation pipeline (`~/.claude/bin/delegate`, `deepseek` by default, plus
  `free` / `nvidia` / `openrouter`). Zero Claude tokens. **Default tier for both
  implementation and review.** `deepseek` is the default backend: cheap, fast and reliable.
  `free` (OmniRoute) is the only local tier and has no spend cap, though it is not unlimited:
  its pool drains under load. It is opt-in, because on real work it passed verify 0 times in
  14 runs since 2026-12-01 while `deepseek` passed 23 of 27, and its escalation to `deepseek`
  only fires on a transport error, so a `free` run that answers with broken code is never
  escalated. `nvidia` / `openrouter` are remote (credits, or free-with-daily-limits).
- **Tier A** = Claude subagents (the Agent tool: `haiku` / `sonnet` / `opus`). Costs Claude
  tokens. Escape hatch only.

## Routing (decide per task, on three axes)

Any single axis landing in the "escalate" column sends that task to Tier A. Otherwise Tier B.

- **Complexity:** anything specifiable and diff-verifiable, from boilerplate up to a whole
  module or a real refactor -> Tier B (do not pick a backend, see below); needs broad
  codebase judgment -> Tier A subagent (`sonnet` / `opus`).
- **Iteration depth:** verifiable in ~one shot (you run verify once and commit) -> Tier B; a
  long autonomous run-fail-edit loop, or needs a live service / Docker / the app running ->
  Tier A subagent.
- **Sensitivity:** ordinary code -> Tier B; security-sensitive or full-context debugging ->
  Tier A, or handle it yourself.

### Tier B backend: let it default

Once a task is Tier B, **do not pick a backend**: run `delegate "<task>"` and let the CLI
default to `deepseek`, the tier that passes verify on real work. Naming no backend is still
the right habit, it now means `deepseek` rather than `free`. Name a backend only for the
specific jobs below.

- **`free` (OmniRoute, $0 local, no spend cap but not unlimited):** opt-in, for mechanical
  work you will verify: `delegate free "<task>"`. Slow, and the pool drains under sustained
  load (`403 insufficient_quota` / `429`), which the spare model ids and the automatic
  escalation to `deepseek` cover. It is no longer the default because on real work it passed
  verify 0 times in 14 runs since 2026-12-01 while `deepseek` passed 23 of 27, and the
  escalation only fires on a transport error, so a `free` run that answers with broken code
  is never escalated.
- **`openrouter` ($0 `:free`, rate-limited):** the **free-remote fallback** when OmniRoute is
  dry, preferred over `nvidia` so nvidia's finite credits stay in reserve; and the **pin
  lever** for a specific fast/quality free model, one not on the nvidia account, or a
  **vision** model (`--model ...-vl:free --image <path|url>`). `:free` is rate-limited
  (~50/day at $0) and slow, so not for high volume or when you are blocking on the result.
- **`nvidia` (free trial credits, finite):** a **stronger free model** than a `:free` id when
  those are too weak; used after openrouter because credits are exhaustible. `--list-models`
  first.
- **`deepseek` (cheap, fast, reliable, ~Sonnet-class):** the default, applied for you, and
  the tier for **reviews**. Name it explicitly only to pin `--model` or to be sure the run
  does not start anywhere else.
- **`kimi` (premium):** only when the user asks.

One line: default and reviews -> `deepseek`; `free` only when you opt in for mechanical work
you will verify; pinned or vision model -> `openrouter --model` (`--image` for vision), with
`nvidia` for a stronger free model than a `:free` id gives. Confirm any pick with
`delegate <backend> --list-models`; `MODELS.md` has the current shortlist.

**Cost gate (your call).** Delegation is not free of *your* tokens: the brief, the review,
and any re-run all cost Claude tokens. Before routing a task to Tier B, weigh that overhead
against just doing it inline. If the brief plus review would cost as much as or more than the
inline edit, do it inline. The pipeline only saves tokens when the work is bulkier than its
description, which is why one-liners and edits smaller than their own spec stay in-session.

## Before the first task: your own setting

Once per plan run, run `delegate advise --task "<task 1 title>" --task "<task 2 title>" ...`
(one `--task` per plan task). If it prints a line, show it to the user verbatim before starting.
It recommends the orchestrator's own model and effort for this phase and these tasks. It is
advice only: never change the model or effort yourself.

## The loop, per task

1. **Brief.** Write a tight, self-contained brief: exact files, the precise change, a pattern
   to mirror, exact values. The worker has zero conversation context. Do this reasoning
   yourself, cheaply. Save it to `brief.md` (or a per-task file) so the review step can cite it.
2. **Check the tree.** `git status --short`. If there are unrelated uncommitted changes, note
   them so the worker's diff stays attributable (offer to stash, do not stash without asking).
3. **Run it.** Name no backend: the CLI runs the machine's default tier (`deepseek`, or
   whatever `default_backend` is set to in `~/.claude/delegate.config.json`), so there is no
   tier to route. Hand off with verify + commit so you get back a
   tested, committed result:
   ```bash
   ~/.claude/bin/delegate \
     --verify "<test or typecheck command>" \
     --commit "<clear message>, per brief" \
     "<the full brief>"
   ```
   Allow minutes if you opted into `free`: that tier is slow. `deepseek` is usually seconds.
   On Windows, `--verify` runs through `cmd.exe`: pass one command, not a bash `&&` / `;`
   chain.
4. **On red.** A failed verify exits 2 and commits nothing, printing the command output. Read
   that output and either **re-delegate** with the failure folded in as a sharper spec, or
   **escalate** that task to a Tier A subagent (it hit the iteration-depth axis).
   **Exit 3 is different: the worker made no edits and verify never ran.** Nothing is wrong
   with the code, so do not fold a test failure into the spec. Re-read the brief for
   something it could not act on, or a change that was already present.
5. **Review (Tier B).** Have a second worker review the committed diff against the brief:
   ```bash
   git show HEAD > review.diff
   ~/.claude/bin/delegate deepseek \
     "Review the diff in review.diff against the brief in brief.md. Report spec compliance and code quality, most severe first. Do not edit anything."
   ```
   **Adjudicate** the review yourself: accept, fix small issues inline with Edit, or
   re-delegate with a sharper spec. Clean up the scratch files (`review.diff`, `brief.md`)
   when done, or keep them git-ignored.
6. **Escalate to Tier A** only when the loop cannot converge, or the task hits one of the axes
   above. Dispatch a subagent via the Agent tool with the same brief plus the failure context.

## Guardrails

- Never write implementation code yourself when a tier can, that is the whole point.
- The worker **model** never runs shell or git. Only your `--verify` / `--commit` flags do.
- Delegating sends repo content to external providers. Skip Tier B for sensitive repos, or
  when the user has said not to delegate this session, keep those tasks in-session.
- If `delegate` errors that a backend needs a key or that OmniRoute is not running (for
  `free`), relay the fix instead of retrying blindly.
