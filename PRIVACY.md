# Privacy policy

**Delegation Pipeline** is a command-line tool that runs entirely on your machine. There is
no service behind it, no account, and no server operated by its author. Nothing in this
project reports to the author, and the author receives no data about you or your use of it.

Last updated: 2026-11-18. This policy covers the `delegation-pipeline` plugin, in both of its
forms, and the `delegate` worker. The full plugin (installed from this repository's marketplace)
ships the worker. The directory edition (the `directory-plugin/` folder) ships only skills and
commands: it sends nothing and runs nothing itself, and the worker it tells Claude to use is
installed separately from this repository.

## What the author collects

Nothing. There is no telemetry, no analytics, no crash reporting, no license check, and no
update ping. The project has no server to collect anything with.

## What leaves your machine, and where it goes

The tool's purpose is to send a coding task to a language model that you choose. When you run
a delegation, it sends to **the backend you configured**, and only to that backend:

- the task description you (or Claude, on your instruction) wrote, and
- the contents of files it reads or edits inside the repository you ran it in.

The destination is whichever OpenAI-compatible endpoint your configuration names. The
defaults ship in [`config.example.json`](config.example.json) and you can change any of them
in `~/.claude/delegate.config.json`:

| Backend | Endpoint | Operated by |
| --- | --- | --- |
| `free` | `http://localhost:20128/v1` | An OmniRoute gateway you run. It is a router, so it forwards your request to an upstream provider |
| `deepseek` | `api.deepseek.com` | DeepSeek |
| `kimi` | `api.moonshot.ai` | Moonshot |
| `nvidia` | `integrate.api.nvidia.com` | NVIDIA |
| `openrouter` | `openrouter.ai` | OpenRouter, which forwards to the model's provider |

`delegate advise` is the one command that reads more than the repository: it reads Claude Code
transcripts under `~/.claude/projects` and the local ledger, on this machine only, and sends
nothing anywhere. The full plugin's `UserPromptSubmit` hook runs the same read once per session,
at the first prompt, and prints the advice into that session's context; it sends nothing either.

**Once your data reaches one of those providers, that provider's privacy policy governs it,
not this one.** What they retain, whether they train on it, and for how long are their terms
to state and yours to check. This project has no control over and no visibility into any of it.

One further outbound request exists: if you pass `--image <url>`, or the worker model calls
its `view_image` tool with a URL, the tool issues a plain `GET` to that URL. It sends no
credentials and no repository content, only a `User-Agent`. The image it fetches is then sent
to your chosen backend as part of the request.

## Credentials

API keys are read from the environment variables named in your configuration
(`DEEPSEEK_API_KEY`, `OPENROUTER_API_KEY`, `NVIDIA_API_KEY`, `MOONSHOT_API_KEY`), or from an
`api_key` value you place in `~/.claude/delegate.config.json`.

Each key is sent only to the provider it belongs to, as that provider's `Authorization`
header. Keys are never logged, never written to the usage ledger described below, never sent
to the author, and never sent to any host other than the one they authenticate.

## What is stored on your machine

Two files, both under `~/.claude/`, both local and never transmitted:

- **`~/.claude/delegate.config.json`** holds your backend configuration, including any API key
  you choose to put there rather than in your environment.
- **`~/.claude/delegate-usage.jsonl`** is a usage ledger with one line per run: timestamp,
  backend, model, token counts, how many files were edited (a count, never the names or the
  contents), elapsed time, the repository's **directory name** (not its path and not its
  contents), and whether verify and commit succeeded. A run that failed outright adds a line
  marked `"ok": false` carrying the backend's error text, so a provider's own message can
  appear here. It exists so `delegate --stats` can show you what you have spent. Delete the
  file at any time to clear it; it is recreated on the next run.

`~/.claude/bin/delegate` is a launcher script. The full plugin writes it at the start of a
Claude Code session; with the directory edition, `install.sh` / `install.ps1` writes it when you
run the installer. The directory edition writes nothing itself.

Inside the repository you invoke it in, a **failed** run writes too: worker edits are
all-or-nothing, so if the backend dies mid-run the tool restores the files it had changed
from an in-memory snapshot of their original bytes, and deletes any file the run created.
Those snapshots live in memory for the length of the run and are never written to disk or
sent anywhere. Nothing outside that repository is touched.

## What the tool will not do

The worker model can read, search, and edit files inside the repository you invoke it in. It
**cannot** run shell commands, use git, or read or write anything outside that directory. The
`--verify` and `--commit` flags are executed by the command-line harness on your instruction,
never by the model.

## Children

This project is a developer tool and is not directed at children under 13, or under 16 where
that is the applicable age. It collects no personal information from anyone.

## Your choices

Delegation never happens on its own. Every run is started by you, or by Claude acting on an
instruction you gave it. To send nothing anywhere, do not run `delegate`. To keep a specific
repository out of it, do not delegate in that repository, or tell Claude not to. To keep your
data off third-party servers entirely, point the `free` backend at a model you host yourself:
any OpenAI-compatible endpoint works.

## Changes

Changes to this policy are made in this file, in a public repository, with full history. The
"last updated" date above records the most recent one.

## Contact

Open an issue at
<https://github.com/aayushpokhrel1/delegation-pipeline/issues>.
