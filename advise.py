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
import subprocess
import sys
from typing import List, Optional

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


def _record_tokens(usage: dict):
    """(input, output, cache_write, cache_read, weighted) for one usage dict."""
    inp = int(usage.get("input_tokens") or 0)
    out = int(usage.get("output_tokens") or 0)
    cache_read = int(usage.get("cache_read_input_tokens") or 0)
    cache_write = int(usage.get("cache_creation_input_tokens") or 0)
    weighted = (inp * WEIGHTS["input"] + out * WEIGHTS["output"]
                + cache_read * WEIGHTS["cache_read"])
    creation = usage.get("cache_creation")
    if isinstance(creation, dict):
        weighted += (int(creation.get("ephemeral_5m_input_tokens") or 0)
                     * WEIGHTS["cache_write_5m"])
        weighted += (int(creation.get("ephemeral_1h_input_tokens") or 0)
                     * WEIGHTS["cache_write_1h"])
    else:
        weighted += cache_write * WEIGHTS["cache_write_5m"]
    return inp, out, cache_write, cache_read, float(weighted)


def load_sessions(projects_dir: str, since: datetime.datetime) -> List[Session]:
    """Every assistant session under `projects_dir` that ended at or after `since`.

    Reads the transcript JSONL files Claude Code writes, one directory per project.
    A line that does not parse is skipped rather than fatal: a transcript is
    appended to while it is being read, so a truncated last line is normal.
    """
    sessions = []
    for path in sorted(glob.glob(os.path.join(projects_dir, "*", "*.jsonl"))):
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
