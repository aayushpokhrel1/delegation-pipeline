#!/usr/bin/env python3
"""The engine behind `delegate advise`, which recommends an orchestrator model and effort
per project phase and task. Advise only: it prints a recommendation and never runs a model,
and it makes no network call of any kind."""
import collections
import datetime
import glob
import json
import os
import re
import statistics
import subprocess
import sys
from typing import List, Optional, Tuple

PHASES = ("idea", "spec", "building", "testing", "shipped", "parked")

Phase = collections.namedtuple("Phase", "word since note")

_PHASE_LINE = re.compile(
    r"^\s*([A-Za-z]+)\s*\(since\s+(\d{4}-\d{2}-\d{2})\)\s*(?::\s*(.*))?$")


def parse_phase_line(line: str) -> Optional[Phase]:
    """Parse "building (since 2026-11-20): note" into a Phase, or None."""
    m = _PHASE_LINE.match(line or "")
    if not m:
        return None
    word = m.group(1).lower()
    if word not in PHASES:
        return None
    try:
        since = datetime.date.fromisoformat(m.group(2))
    except ValueError:
        return None
    return Phase(word, since, (m.group(3) or "").strip())


def read_phase(claude_md_text: str) -> Optional[Phase]:
    """Find the "## Phase" heading in a CLAUDE.md and parse the first non-blank line after it."""
    lines = (claude_md_text or "").splitlines()
    for i, line in enumerate(lines):
        if line.strip().lower() != "## phase":
            continue
        for nxt in lines[i + 1:]:
            if not nxt.strip():
                continue
            if nxt.strip().startswith("#"):
                return None
            return parse_phase_line(nxt)
        return None
    return None


# --------------------------------------------------------------------------- #
# History: what the subscription actually spent, and what went wrong
# --------------------------------------------------------------------------- #

# API price ratios relative to input tokens, used only as a proxy for how much
# subscription limit a session used. Never sum raw token counts: cache reads
# dominate a raw sum.
WEIGHTS = {"input": 1.0, "output": 5.0, "cache_write_5m": 1.25,
           "cache_write_1h": 2.0, "cache_read": 0.1}

# A delegation that starts this soon after a failed one is counted as rework: the
# orchestrator was fixing what the worker got wrong, not starting something new.
REDELEGATE_WINDOW_MIN = 30

Session = collections.namedtuple(
    "Session",
    "session_id cwd start end model effort input output cache_write cache_read weighted")


def _parse_ts(s) -> Optional[datetime.datetime]:
    """Parse an ISO timestamp into an aware UTC datetime, or None.

    A trailing "Z" is replaced by hand: datetime.fromisoformat on 3.8 rejects it.
    """
    if not isinstance(s, str) or not s:
        return None
    text = s.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=datetime.timezone.utc)
    return parsed.astimezone(datetime.timezone.utc)


def _most_common(values):
    """The most common non-None value, or None when every value is None."""
    seen = collections.Counter(v for v in values if v is not None)
    if not seen:
        return None
    return seen.most_common(1)[0][0]


def _as_int(v) -> int:
    """A token count from a transcript value, or 0 when it is not a number.

    A malformed field must cost that one field, not the whole scan: one bad value
    used to raise out of load_sessions and lose every session in the directory.
    """
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def _record_tokens(usage: dict):
    """(input, output, cache_write, cache_read, weighted) for one usage dict."""
    inp = _as_int(usage.get("input_tokens"))
    out = _as_int(usage.get("output_tokens"))
    cache_read = _as_int(usage.get("cache_read_input_tokens"))
    cache_write = _as_int(usage.get("cache_creation_input_tokens"))
    weighted = (inp * WEIGHTS["input"] + out * WEIGHTS["output"]
                + cache_read * WEIGHTS["cache_read"])
    creation = usage.get("cache_creation")
    if isinstance(creation, dict):
        weighted += (_as_int(creation.get("ephemeral_5m_input_tokens"))
                     * WEIGHTS["cache_write_5m"])
        weighted += (_as_int(creation.get("ephemeral_1h_input_tokens"))
                     * WEIGHTS["cache_write_1h"])
    else:
        weighted += cache_write * WEIGHTS["cache_write_5m"]
    return inp, out, cache_write, cache_read, float(weighted)


def _encode_project_dir(path: str) -> str:
    """The transcript folder name Claude Code gives a session whose cwd is `path`.

    Every character that is not an ASCII letter or digit becomes "-", so
    `C:\\Users\\me\\dev\\app` is `C--Users-me-dev-app`. Used only to pick folders to
    scan; the session's real cwd is still read from each record.
    """
    return re.sub(r"[^A-Za-z0-9]", "-", path)


def load_sessions(projects_dir: str, since: datetime.datetime,
                  only_cwd: Optional[str] = None) -> List[Session]:
    """Every assistant session under `projects_dir` that ended at or after `since`.

    Reads the transcript JSONL files Claude Code writes, one directory per project.
    A line that does not parse is skipped rather than fatal: a transcript is
    appended to while it is being read, so a truncated last line is normal.

    `only_cwd` narrows the scan to that one project's folders, plus its worktrees,
    which Claude Code names `<encoded cwd>-<worktree>`. None scans every project.
    """
    if only_cwd is None:
        folders = sorted(glob.glob(os.path.join(projects_dir, "*")))
    else:
        encoded = _encode_project_dir(only_cwd)
        try:
            names = sorted(os.listdir(projects_dir))
        except OSError:
            names = []
        folders = [os.path.join(projects_dir, name) for name in names
                   if name == encoded or name.startswith(encoded + "-")]
    sessions = []
    paths = []
    for folder in folders:
        paths.extend(glob.glob(os.path.join(folder, "*.jsonl")))
    for path in sorted(paths):
        stem = os.path.splitext(os.path.basename(path))[0]
        starts, ends, cwds, models, efforts = [], [], [], [], []
        totals = [0, 0, 0, 0]
        weighted = 0.0
        session_id = None
        try:
            handle = open(path, "r", encoding="utf-8", errors="replace")
        except OSError:
            continue
        with handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(rec, dict) or rec.get("type") != "assistant":
                    continue
                ts = _parse_ts(rec.get("timestamp"))
                cwd = rec.get("cwd")
                if ts is None or not cwd:
                    continue
                if session_id is None:
                    session_id = rec.get("sessionId") or stem
                starts.append(ts)
                ends.append(ts)
                cwds.append(cwd)
                efforts.append(rec.get("effort"))
                message = rec.get("message")
                if not isinstance(message, dict):
                    continue
                model = message.get("model")
                if model != "<synthetic>":
                    models.append(model)
                usage = message.get("usage")
                if not isinstance(usage, dict):
                    continue
                inp, out, cache_write, cache_read, w = _record_tokens(usage)
                totals[0] += inp
                totals[1] += out
                totals[2] += cache_write
                totals[3] += cache_read
                weighted += w
        if not starts:
            continue
        start, end = min(starts), max(ends)
        if end < since:
            continue
        sessions.append(Session(
            session_id or stem, _most_common(cwds), start, end,
            _most_common(models), _most_common(efforts),
            totals[0], totals[1], totals[2], totals[3], weighted))
    sessions.sort(key=lambda s: s.start)
    return sessions


def _git(repo: str, *args: str) -> Optional[str]:
    """stdout of a git command run in `repo`, or None when it fails or git is absent."""
    try:
        proc = subprocess.run(["git", "-C", repo] + list(args), capture_output=True,
                              text=True, encoding="utf-8", errors="replace", timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout


def phase_history(repo: str) -> List[Phase]:
    """Every phase the repo's CLAUDE.md has declared, oldest first.

    The git log is the history: each commit's diff of CLAUDE.md carries the phase
    line it added. The working copy is read too, so an uncommitted phase counts.
    """
    found = []
    out = _git(repo, "log", "-p", "--format=", "--", "CLAUDE.md")
    for line in (out or "").splitlines():
        if not line.startswith("+") or line.startswith("+++"):
            continue
        phase = parse_phase_line(line[1:])
        if phase is not None:
            found.append(phase)
    claude_md = os.path.join(repo, "CLAUDE.md")
    if os.path.isfile(claude_md):
        try:
            with open(claude_md, "r", encoding="utf-8", errors="replace") as f:
                current = read_phase(f.read())
        except OSError:
            current = None
        if current is not None:
            found.append(current)
    unique = []
    for phase in found:
        if phase not in unique:
            unique.append(phase)
    unique.sort(key=lambda p: p.since)
    return unique


def phase_at(history: List[Phase], when: datetime.date) -> Optional[Phase]:
    """The phase in force on `when`: the last one that had started by then."""
    current = None
    for phase in history:
        if phase.since <= when:
            current = phase
    return current


def _same_repo(row: dict, cwd: str) -> bool:
    """True when a ledger row belongs to the repo at `cwd`.

    Old rows only have a basename, and worktrees appear as `<repo>-<worktree>`;
    the prefix match accepts a rare false merge on old data.
    """
    repo_path = row.get("repo_path")
    if repo_path:
        return (os.path.normcase(os.path.normpath(str(repo_path)))
                == os.path.normcase(os.path.normpath(cwd)))
    base = os.path.basename(os.path.normpath(cwd))
    return (row.get("repo") == base
            or str(row.get("repo", "")).startswith(base + "-"))


def rows_for_session(s: Session, rows: List[dict]) -> List[dict]:
    """The ledger rows that fall inside a session's window and repo."""
    mine = []
    for row in rows:
        ts = _parse_ts(row.get("ts"))
        if ts is None:
            continue
        if s.start <= ts <= s.end and _same_repo(row, s.cwd):
            mine.append(row)
    return mine


def revert_times(repo: str, since: datetime.datetime) -> List[datetime.datetime]:
    """Commit times of the reverts in `repo` since `since`."""
    out = _git(repo, "log", "--since=" + since.isoformat(), "--format=%cI",
               "--grep=^Revert")
    if out is None:
        return []
    times = []
    for line in out.splitlines():
        ts = _parse_ts(line.strip())
        if ts is not None:
            times.append(ts)
    return times


def rework_count(s: Session, rows: List[dict],
                 reverts: List[datetime.datetime]) -> int:
    """How much of a session was spent undoing work: failed verifies, delegations
    that followed a failure within REDELEGATE_WINDOW_MIN, and reverts."""
    mine = rows_for_session(s, rows)
    failed = [r for r in mine if r.get("verify") == "failed"]
    count = len(failed)
    window = datetime.timedelta(minutes=REDELEGATE_WINDOW_MIN)
    failed_times = [t for t in (_parse_ts(r.get("ts")) for r in failed) if t is not None]
    for row in mine:
        ts = _parse_ts(row.get("ts"))
        if ts is None:
            continue
        # A failed row is already counted above; counting it again for sitting in
        # an earlier failure's window would double it.
        if row.get("verify") == "failed":
            continue
        if any(t < ts <= t + window for t in failed_times):
            count += 1
    for t in reverts:
        if s.start <= t <= s.end:
            count += 1
    return count


# Order is classifier precedence: the first type with a matching keyword wins.
TASK_TYPES = ("security", "debug", "design", "test", "docs", "chore", "build")

TASK_KEYWORDS = {
    "security": ("auth", "token", "leak", "secret", "secrets", "permission",
                 "permissions", "vulnerability", "xss", "csrf", "injection",
                 "password", "security"),
    "debug": ("debug", "bug", "flaky", "crash", "broken", "traceback", "regression",
              "failing"),
    "design": ("design", "schema", "architecture", "spec", "interface", "boundary"),
    "test": ("test", "tests", "coverage", "pytest"),
    "docs": ("readme", "docs", "doc", "documentation", "changelog", "comment",
             "comments"),
    "chore": ("rename", "bump", "format", "lint", "cleanup", "deps", "dependency"),
    "build": ("implement", "add", "build", "feature", "create"),
}


def classify(text: str) -> Optional[str]:
    """Return the first task type (in TASK_TYPES order) whose keyword appears in `text`."""
    if not text:
        return None
    words = set(re.findall(r"[a-z0-9]+", text.lower()))
    for task_type in TASK_TYPES:
        for keyword in TASK_KEYWORDS[task_type]:
            if keyword in words:
                return task_type
    return None


TASK_DELTA = {"design": 1, "debug": 1, "security": 1, "build": 0,
              "test": -1, "docs": -1, "chore": -1}

NEVER_DOWN = {"design", "debug", "security"}

# The ladder is effort-only on purpose: whether an older Opus uses less subscription
# limit is an open research item, so no version rung until that is measured.
DEFAULT_ADVISOR = {
    "ladder": [
        {"model": "claude-opus-5-5", "effort": "low"},
        {"model": "claude-opus-5-5", "effort": "medium"},
        {"model": "claude-opus-5-5", "effort": "high"},
    ],
    "phase_rung": {"idea": 1, "spec": 1, "building": 1, "testing": 0, "shipped": 0,
                   "parked": 0},
    "no_phase_rung": 1,
}


def _valid_ladder(ladder) -> bool:
    if not isinstance(ladder, list) or not ladder:
        return False
    for rung in ladder:
        if not isinstance(rung, dict):
            return False
        if not isinstance(rung.get("model"), str):
            return False
        if not isinstance(rung.get("effort"), str):
            return False
    return True


def advisor_config(cfg: dict) -> dict:
    """The default advisor config with the user's `advisor` block overlaid, then validated."""
    adv = json.loads(json.dumps(DEFAULT_ADVISOR))
    user = (cfg or {}).get("advisor", {})
    if isinstance(user, dict):
        for key, value in user.items():
            adv[key] = value
    if not _valid_ladder(adv.get("ladder")):
        sys.stderr.write("advise: invalid advisor.ladder in config, using the default\n")
        adv["ladder"] = json.loads(json.dumps(DEFAULT_ADVISOR["ladder"]))
    if not isinstance(adv.get("phase_rung"), dict):
        adv["phase_rung"] = json.loads(json.dumps(DEFAULT_ADVISOR["phase_rung"]))
    return adv


def pick_rung(adv: dict, phase: Optional[Phase], tasks: List[Optional[str]]) -> int:
    """The ladder index to recommend: the phase's rung, raised by the hardest task in the run."""
    top = len(adv["ladder"]) - 1
    if phase:
        base = adv["phase_rung"].get(phase.word, adv["no_phase_rung"])
    else:
        base = adv["no_phase_rung"]
    base = max(0, min(top, base))
    if not tasks:
        return base
    # Start at 0, not base: starting at base would stop a docs or chore task from ever
    # moving the advice down a rung.
    best = 0
    for t in tasks:
        r = base + TASK_DELTA.get(t, 0)
        r = max(0, min(top, r))
        if t in NEVER_DOWN:
            r = max(r, base)
        best = max(best, r)
    return best


# --------------------------------------------------------------------------- #
# Report: what the sessions actually did, per project and phase
# --------------------------------------------------------------------------- #

PROJECTS_DIR = os.path.join(os.path.expanduser("~"), ".claude", "projects")
HISTORY_DAYS = 60


def _short_model(model) -> str:
    """`claude-opus-5-5` -> `opus-5-5`, so a settings column stays narrow."""
    if not model:
        return "?"
    text = str(model)
    if text.startswith("claude-"):
        text = text[len("claude-"):]
    return text or "?"


def _compact(n) -> str:
    """A token count in compact form: 950, 12.3k, 4.1M."""
    try:
        value = float(n or 0)
    except (TypeError, ValueError):
        value = 0.0
    sign = "-" if value < 0 else ""
    value = abs(value)
    if value >= 1e6:
        return "%s%.1fM" % (sign, value / 1e6)
    if value >= 1e3:
        return "%s%.1fk" % (sign, value / 1e3)
    return "%s%d" % (sign, int(round(value)))


def _median_int(values) -> int:
    return int(round(statistics.median(values))) if values else 0


def _settings_label(sessions: List[Session]) -> str:
    """`opus-5-5/medium x12, opus-5-5/low x3`, most common first."""
    counts = collections.Counter(
        "%s/%s" % (_short_model(s.model), s.effort or "?") for s in sessions)
    return ", ".join("%s x%d" % (label, n) for label, n in counts.most_common())


def _phase_rank(word: str) -> int:
    if word in PHASES:
        return PHASES.index(word)
    return len(PHASES)


def report_rows(sessions: List[Session], ledger: List[dict]) -> List[dict]:
    """One row per (project, phase) over `sessions`, sorted for printing."""
    histories = {}
    reverts_by_cwd = {}
    groups = collections.OrderedDict()
    for s in sessions:
        cwd = s.cwd
        if cwd not in histories:
            histories[cwd] = phase_history(cwd)
        phase = phase_at(histories[cwd], s.start.date())
        word = phase.word if phase else "none"
        project = os.path.basename(os.path.normpath(cwd))
        groups.setdefault((project, word), []).append(s)

    rows = []
    for (project, word), group in groups.items():
        cwd = group[0].cwd
        if cwd not in reverts_by_cwd:
            reverts_by_cwd[cwd] = revert_times(cwd, min(s.start for s in group))
        reverts = reverts_by_cwd[cwd]
        reworked = sum(1 for s in group if rework_count(s, ledger, reverts) > 0)
        rows.append({
            "project": project,
            "phase": word,
            "sessions": len(group),
            "settings": _settings_label(group),
            "median_input": _median_int([s.input for s in group]),
            "median_output": _median_int([s.output for s in group]),
            "median_cache_write": _median_int([s.cache_write for s in group]),
            "median_cache_read": _median_int([s.cache_read for s in group]),
            "median_weighted": _median_int([s.weighted for s in group]),
            "rework_rate": float(reworked) / len(group),
        })
    rows.sort(key=lambda r: (r["project"], _phase_rank(r["phase"])))
    return rows


REPORT_FOOTER = ("weighted = input + 5x output + 1.25x/2x cache write (5m/1h) "
                 "+ 0.1x cache read: an API-price proxy for limit usage, not a bill.")


def format_report(rows: List[dict], days: int) -> str:
    """A fixed-width table of report_rows(), or a one-line "nothing to show"."""
    if not rows:
        return "no sessions in the last %d days" % days
    header = ("project", "phase", "sessions", "settings", "input", "output",
              "cache write", "cache read", "weighted", "rework")
    body = []
    for r in rows:
        body.append((
            str(r["project"]), str(r["phase"]), str(r["sessions"]),
            str(r["settings"]), _compact(r["median_input"]),
            _compact(r["median_output"]), _compact(r["median_cache_write"]),
            _compact(r["median_cache_read"]), _compact(r["median_weighted"]),
            "%d%%" % int(round(r["rework_rate"] * 100)),
        ))
    widths = [max(len(header[i]), max(len(row[i]) for row in body))
              for i in range(len(header))]

    def _line(cells):
        return "  ".join(cell.ljust(widths[i]) for i, cell in enumerate(cells)).rstrip()

    lines = [_line(header), _line(tuple("-" * w for w in widths))]
    lines.extend(_line(row) for row in body)
    lines.append("")
    lines.append(REPORT_FOOTER)
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# The advice line
# --------------------------------------------------------------------------- #

STALE_COMMITS = 10


def _last_assistant_setting(path: str) -> Tuple[Optional[str], Optional[str]]:
    """(model, effort) from the last assistant record in a transcript, or (None, None)."""
    model = None
    effort = None
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(rec, dict) or rec.get("type") != "assistant":
                    continue
                message = rec.get("message")
                if not isinstance(message, dict):
                    continue
                found = message.get("model")
                if not found or found == "<synthetic>":
                    continue
                model = found
                effort = rec.get("effort")
    except OSError:
        return None, None
    return model, effort


def _settings_effort() -> Optional[str]:
    """`effortLevel` from ~/.claude/settings.json, or None."""
    path = os.path.join(os.path.expanduser("~"), ".claude", "settings.json")
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    level = data.get("effortLevel")
    return level if isinstance(level, str) else None


def current_setting(payload: dict,
                    projects_dir: str) -> Tuple[Optional[str], Optional[str]]:
    """(model, effort) the current session is running, best effort, never raising.

    Which fields a real hook payload carries is checked in the hook task; until
    then every shape below is accepted, in this order: the payload itself, the
    last assistant record in its transcript, the newest other transcript in that
    folder, then `effortLevel` from ~/.claude/settings.json.
    """
    payload = payload if isinstance(payload, dict) else {}
    model = payload.get("model")
    if isinstance(model, dict):
        model = model.get("id")
    if not isinstance(model, str) or not model:
        model = None
    effort = payload.get("effort")
    if isinstance(effort, dict):
        effort = effort.get("level")
    if not isinstance(effort, str) or not effort:
        effort = None
    if model and effort:
        return model, effort

    transcript = payload.get("transcript_path")
    if isinstance(transcript, str) and transcript:
        found_model, found_effort = _last_assistant_setting(transcript)
        model = model or found_model
        effort = effort or found_effort
        if model and effort:
            return model, effort
        folder = os.path.dirname(os.path.abspath(transcript))
        newest = None
        newest_mtime = None
        try:
            names = glob.glob(os.path.join(folder, "*.jsonl"))
        except OSError:
            names = []
        for path in names:
            if os.path.abspath(path) == os.path.abspath(transcript):
                continue
            try:
                mtime = os.path.getmtime(path)
            except OSError:
                continue
            if newest_mtime is None or mtime > newest_mtime:
                newest, newest_mtime = path, mtime
        if newest:
            found_model, found_effort = _last_assistant_setting(newest)
            model = model or found_model
            effort = effort or found_effort
    if model and effort:
        return model, effort
    return model, effort or _settings_effort()


def stale_clause(repo: str, phase: Phase) -> str:
    """A warning when the declared phase looks out of date, or ""."""
    if phase is None:
        return ""
    if phase.word in ("shipped", "parked"):
        out = _git(repo, "rev-list", "--count",
                   "--since=" + phase.since.isoformat(), "HEAD")
        if out is None:
            return ""
        try:
            n = int(out.strip() or 0)
        except ValueError:
            return ""
        if n >= STALE_COMMITS:
            return "Phase may be stale: %d commits since %s." % (n, phase.word)
        return ""
    if phase.word in ("idea", "spec"):
        out = _git(repo, "log", "--since=" + phase.since.isoformat(),
                   "--format=%x00", "--name-only")
        if out is None:
            return ""
        n = 0
        for chunk in out.split("\x00"):
            paths = [p.strip() for p in chunk.splitlines() if p.strip()]
            if any(not p.endswith(".md") and not p.startswith("docs/") for p in paths):
                n += 1
        if n >= STALE_COMMITS:
            return "Phase may be stale: %d code commits since %s." % (n, phase.word)
    return ""


def _current_label(model: Optional[str], effort: Optional[str]) -> str:
    if model and effort:
        return "%s %s" % (model, effort)
    if model or effort:
        return "%s %s" % (model or "unknown", effort or "unknown")
    return "unknown"


# Ask first, never write: the user decided the phase line is proposed, not added silently.
ASK_FOR_PHASE = ("Claude: this repo has no valid `## Phase` line in its root CLAUDE.md. "
                 "Work out the phase from the repo (handover, recent commits, open work), "
                 "propose one line to the user as `<word> (since YYYY-MM-DD): <note>` "
                 "(word one of " + " ".join(PHASES) + "), and add it under the title "
                 "only after they say yes.")

NO_HISTORY_EVIDENCE = ("not loaded (history too slow for a hook; "
                       "run delegate advise --report)")


def advise_line(repo: str, tasks: List[Optional[str]], model: Optional[str],
                effort: Optional[str], adv: dict, sessions: Optional[List[Session]],
                ledger: List[dict]) -> Optional[str]:
    """The one-line recommendation, or None when the session already runs it.

    `sessions=None` means the history was not loaded, which is what the hook does
    when the scan is too slow to hold up a prompt: the line then says so instead of
    claiming there is no evidence.
    """
    history = phase_history(repo)
    phase = phase_at(history, datetime.date.today())
    rung = pick_rung(adv, phase, tasks)
    target = adv["ladder"][rung]
    target_model = target["model"]
    target_effort = target["effort"]

    if model is None and effort is not None:
        matches = effort == target_effort
    else:
        matches = model == target_model and effort == target_effort
    # A missing phase is never silent: the line is how Claude learns to ask for one.
    if matches and phase is not None:
        return None

    if phase is not None:
        phase_part = "%s since %s" % (phase.word, phase.since.isoformat())
    else:
        phase_part = "no phase declared"
    wanted = sorted(set(t for t in tasks if t))
    task_part = (", task " + ", ".join(wanted)) if wanted else ""

    base = os.path.basename(os.path.normpath(repo))
    phase_word = phase.word if phase else None
    matching = []
    for s in (sessions or []):
        if os.path.basename(os.path.normpath(s.cwd)) != base:
            continue
        s_phase = phase_at(history, s.start.date())
        s_word = s_phase.word if s_phase else None
        if s_word != phase_word:
            continue
        if s.model != target_model or s.effort != target_effort:
            continue
        matching.append(s)
    if sessions is None:
        evidence = NO_HISTORY_EVIDENCE
    elif not matching:
        evidence = "none yet at %s" % target_effort
    else:
        reverts = revert_times(repo, min(s.start for s in matching))
        reworked = sum(1 for s in matching if rework_count(s, ledger, reverts) > 0)
        pct = int(round(100.0 * reworked / len(matching)))
        evidence = "%d %s sessions at %s, median %s weighted, rework %d%%" % (
            len(matching), phase_word or "unphased", target_effort,
            _compact(statistics.median([s.weighted for s in matching])), pct)

    stale = ""
    if phase is not None:
        clause = stale_clause(repo, phase)
        if clause:
            stale = " " + clause

    return "advise: %s %s (now %s). %s%s. Evidence: %s.%s%s" % (
        target_model, target_effort, _current_label(model, effort),
        phase_part, task_part, evidence, stale,
        "" if phase is not None else " " + ASK_FOR_PHASE)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def main(argv: List[str]) -> int:
    import argparse

    parser = argparse.ArgumentParser(
        prog="delegate advise",
        description="Recommend an orchestrator model and effort for this project, "
                    "or report what past sessions spent. Advise only: it runs no "
                    "model and sends nothing anywhere.")
    parser.add_argument("--report", action="store_true",
                        help="Print per project and phase what past sessions spent")
    parser.add_argument("--days", type=int, default=HISTORY_DAYS,
                        help="How far back to read (default: %d)" % HISTORY_DAYS)
    parser.add_argument("--projects-dir", default=PROJECTS_DIR,
                        help="Claude Code transcript directory (default: %s)" % PROJECTS_DIR)
    parser.add_argument("--ledger", default=None, metavar="PATH",
                        help="Read the usage ledger from PATH instead of the default")
    parser.add_argument("--dir", default=None, help="Repo root (default: cwd)")
    parser.add_argument("--task", action="append", default=None, metavar="TEXT",
                        help="A task about to be run. Repeatable.")
    parser.add_argument("--model", default=None, help="The model the session runs now")
    parser.add_argument("--effort", default=None, help="The effort the session runs now")
    args = parser.parse_args(argv)

    import delegate

    if args.ledger:
        delegate.LEDGER_PATH = args.ledger
    ledger = delegate.read_ledger()
    adv = advisor_config(delegate.load_config())

    since = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(
        days=args.days)
    sessions = load_sessions(args.projects_dir, since)

    if args.report:
        print(format_report(report_rows(sessions, ledger), args.days))
        return 0

    repo = os.path.realpath(args.dir or os.getcwd())
    tasks = [classify(t) for t in (args.task or [])]
    line = advise_line(repo, tasks, args.model, args.effort, adv, sessions, ledger)
    if line is not None:
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
