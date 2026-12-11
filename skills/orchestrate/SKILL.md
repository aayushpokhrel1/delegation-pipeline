---
name: orchestrate
description: "Use when executing a multi-task plan or a build that should be driven off the paid Claude session: one Opus orchestrator routes each task by complexity, iteration depth, and sensitivity to the delegation pipeline (Tier B, default, zero Claude tokens) or a Claude subagent (Tier A, escape hatch). Encodes the routing table and the per-task loop (brief, route + run with --verify/--commit, review with deepseek, escalate only when needed) so the orchestrator invokes one thing instead of re-deriving it. For a single self-contained task, the delegate skill is enough; use this when there is a plan to route across tiers."
---

# orchestrate

Combined orchestration: get work done while spending as little paid Claude usage as possible.
The orchestrator plans, briefs, routes, and reviews. It never writes implementation code
itself.

## The model

- **Orchestrator** = Claude Opus in this session. The only component that spends Claude
  tokens. Holds the plan, writes each brief, routes each task, adjudicates reviews.
- **Tier B** = the delegation pipeline (`~/.claude/bin/delegate`, `deepseek` by default, plus
  `free` / `nvidia` / `openrouter`). Zero Claude tokens. **Default tier for both
  implementation and review.** `deepseek` is the default backend: cheap, fast and reliable.
  `free` (OmniRoute) is the only local tier and has no spend cap, though it is not unlimited:
  its pool drains under load. It is opt-in, because on real work it passed verify 0 times in
  14 runs since 2026-12-01 while `deepseek` passed 23 of 27, and its escalation to `deepseek`
  only fires on a transport error, so a `free` run that answers with broken code is never
  escalated. `nvidia` / `openrouter` are remote (credits, or free-with-daily-limits).
- **Tier A** = Claude subagents (Agent tool: `haiku` / `sonnet` / `opus`). Costs Claude
  tokens. Escape hatch only.

## Routing (per task, three axes)

Any single axis landing in the escalate column sends that task to Tier A; otherwise Tier B.

- **Complexity:** anything specifiable and diff-verifiable, from boilerplate up to a whole
  module or a real refactor -> Tier B (do not pick a backend, see below); needs broad
  codebase judgment -> Tier A `sonnet` / `opus`.
- **Iteration depth:** verifiable in ~one shot -> Tier B; long autonomous run-fail-edit loop,
  or needs a live service / Docker / the app running -> Tier A subagent.
- **Sensitivity:** ordinary code -> Tier B; security-sensitive or full-context debugging ->
  Tier A or the orchestrator itself.

### Tier B backend: let it default

Once a task is Tier B, **do not pick a backend**: run `delegate "<task>"` and let the CLI
default to `deepseek`, the tier that passes verify on real work. Naming no backend is still
the right habit, it now means `deepseek` rather than `free`. Name a backend only for the
specific jobs below:

- **`free` (OmniRoute, $0 local, no spend cap but not unlimited):** opt-in, for mechanical
  work you will verify: `delegate free "<task>"`. Slow, and the pool drains under sustained
  load (`403 insufficient_quota` / `429`), which the spare model ids and the automatic
  escalation to `deepseek` cover. It is no longer the default because on real work it passed
  verify 0 times in 14 runs since 2026-12-01 while `deepseek` passed 23 of 27, and the
  escalation only fires on a transport error, so a `free` run that answers with broken code
  is never escalated.
- **`openrouter` ($0 `:free`, rate-limited):** two jobs. (1) **free-remote fallback** when
  OmniRoute is dry, preferred over `nvidia` so nvidia's finite credits stay in reserve.
  (2) the **pin lever**: a specific fast/quality free model, one not on the nvidia account, or
  a **vision** model (`--model ...-vl:free --image <path|url>`). `:free` ids are rate-limited
  (~50/day at $0, ~1000/day with ~$10 credit) and slow (~3 min/trivial), so not for high
  volume or when you are blocking on the result.
- **`nvidia` (free trial credits, finite):** a **stronger free model** than a `:free` id gives,
  when openrouter's free models are too weak but you still want it free. Second to openrouter
  for ordinary free work because the credits are exhaustible. `--list-models` first, the
  catalog churns.
- **`deepseek` (cheap, fast, reliable, ~Sonnet-class):** the default, applied for you, and
  the tier for **reviews**. Name it explicitly only to pin `--model` or to be sure the run
  does not start anywhere else.
- **`kimi` (premium):** only when the user explicitly asks.

One line: default and reviews -> `deepseek`; `free` only when you opt in for mechanical work
you will verify; pinned or vision model -> `openrouter --model` (`--image` for vision), with
`nvidia` for a stronger free model than a `:free` id gives. Confirm any pick with
`delegate <backend> --list-models`; the delegation-pipeline repo's `MODELS.md` has the
current shortlist.

**Cost gate (your call).** Delegation spends *your* tokens on the brief, the review, and any
re-run. Before routing to Tier B, weigh that against doing the task inline; if the brief plus
review would cost as much as or more than the edit itself, do it inline. The pipeline only
saves tokens when the work is bulkier than its description, so one-liners stay in-session.

## Before the first task: your own setting

Once per plan run, run `delegate advise --task "<task 1 title>" --task "<task 2 title>" ...`
(one `--task` per plan task). If it prints a line, show it to the user verbatim before starting.
It recommends the orchestrator's own model and effort for this phase and these tasks. It is
advice only: never change the model or effort yourself.

## The loop (per task)

1. **Brief.** Tight and self-contained: exact files, the change, a pattern to mirror, exact
   values. Save to `brief.md` so review can cite it. The worker has no conversation context.
2. **Route and run** with verify + commit, so you get back a tested, committed result:
   ```
   ~/.claude/bin/delegate --verify "<test/typecheck cmd>" --commit "<msg>, per brief" "<brief>"
   ```
   Name no backend: it runs the machine's default tier (`deepseek`, or whatever
   `default_backend` names in `~/.claude/delegate.config.json`).
   `--verify` runs after editing; a non-zero exit prints output and exits 2 without
   committing. **Exit 3 means the worker edited nothing**, so verify was not run at all:
   that is a brief it could not act on, not a test failure. `--commit` fires only on green.
   On Windows `--verify` runs through `cmd.exe`, so pass one command, not a `&&` / `;` chain.
   Allow minutes if you opted into `free`: that tier is slow. `deepseek` is usually seconds.
3. **On red** (exit 2, no commit): read the printed output and either re-delegate with the
   failure folded in as a sharper spec, or escalate that task to a Tier A subagent.
4. **Review (Tier B):** `git show HEAD > review.diff`, then
   `delegate deepseek "Review the diff in review.diff against the brief in brief.md; report spec compliance and quality, most severe first. Do not edit."`
   Adjudicate yourself: accept, fix inline, or re-delegate. Clean up scratch files after.
5. **Escalate to Tier A** only when the loop cannot converge or the task hits an axis above.

## Guardrails

- Never write implementation code yourself when a tier can do it.
- The worker **model** never runs shell or git. Only the caller's `--verify` / `--commit`
  flags run commands, so the no-shell / no-git trust boundary stays intact.
- Delegating sends repo content to external providers. Keep sensitive repos, or a session the
  user told you not to delegate, in-session on Tier A or the orchestrator.

For a single self-contained task, the `delegate` skill is enough. Reach for this when there is
a plan to route across tiers.
