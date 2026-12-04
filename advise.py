#!/usr/bin/env python3
"""The engine behind `delegate advise`, which recommends an orchestrator model and effort
per project phase and task. Advise only: it prints a recommendation and never runs a model,
and it makes no network call of any kind."""
import collections
import datetime
import json
import re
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
