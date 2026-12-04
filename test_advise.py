#!/usr/bin/env python3
"""Framework-free checks for advise.py's pure helpers (no network). Run: python test_advise.py"""
import datetime
import os
import tempfile

import delegate

# Hermetic by construction, same as test_delegate.py: no test may read the developer's
# real config or write their real ledger.
_SANDBOX = tempfile.mkdtemp()
delegate.CONFIG_PATH = os.path.join(_SANDBOX, "delegate.config.json")
delegate.LEDGER_PATH = os.path.join(_SANDBOX, "delegate-usage.jsonl")

import advise


def test_contract_lines():
    p = advise.parse_phase_line("building (since 2026-11-20): kitchen sign-off flow")
    assert p == advise.Phase("building", datetime.date(2026, 11, 20), "kitchen sign-off flow")
    assert advise.parse_phase_line("shipped (since 2026-10-01)").note == ""
    assert advise.parse_phase_line("Building (since 2026-11-20)").word == "building"
    assert advise.parse_phase_line("deploying (since 2026-11-20)") is None
    assert advise.parse_phase_line("building") is None


def test_read_phase_finds_heading_and_tolerates_absence():
    assert advise.read_phase("# X\n\n## Phase\n\nspec (since 2026-12-01)\n").word == "spec"
    assert advise.read_phase("# X\nno heading here\n") is None
    assert advise.read_phase("## Phase\nnot a phase\n") is None
    assert advise.read_phase("") is None


def test_classify_precedence():
    assert advise.classify("fix the auth token leak bug") == "security"
    assert advise.classify("debug the flaky upload test") == "debug"
    assert advise.classify("design the schema boundary") == "design"
    assert advise.classify("update the README") == "docs"
    assert advise.classify("hello") is None


def test_pick_rung():
    adv = advise.advisor_config({})
    building = advise.Phase("building", datetime.date(2026, 11, 20), "")
    shipped = advise.Phase("shipped", datetime.date(2026, 10, 1), "")
    assert advise.pick_rung(adv, building, []) == 1
    assert advise.pick_rung(adv, building, ["docs"]) == 0
    assert advise.pick_rung(adv, building, ["design"]) == 2
    assert advise.pick_rung(adv, shipped, ["docs"]) == 0
    assert advise.pick_rung(adv, shipped, ["debug"]) == 1
    assert advise.pick_rung(adv, None, ["chore", "security"]) == 2


def test_bad_user_ladder_falls_back():
    assert advise.advisor_config({"advisor": {"ladder": []}})["ladder"] == advise.DEFAULT_ADVISOR["ladder"]
    custom = [{"model": "claude-fable-5-2", "effort": "medium"}]
    assert advise.advisor_config({"advisor": {"ladder": custom}})["ladder"] == custom


def test_parse_phase_line_rejects_a_bad_date():
    assert advise.parse_phase_line("building (since 2026-13-45)") is None


def test_read_phase_stops_at_the_next_heading():
    assert advise.read_phase("## Phase\n\n## Next\nbuilding (since 2026-11-20)\n") is None


def test_classify_handles_empty_and_none():
    assert advise.classify("") is None
    assert advise.classify(None) is None


def test_advisor_config_does_not_mutate_the_default():
    adv = advise.advisor_config({"advisor": {"no_phase_rung": 0}})
    assert adv["no_phase_rung"] == 0
    assert advise.DEFAULT_ADVISOR["no_phase_rung"] == 1


def test_advisor_config_replaces_a_non_dict_phase_rung():
    adv = advise.advisor_config({"advisor": {"phase_rung": ["nope"]}})
    assert adv["phase_rung"] == advise.DEFAULT_ADVISOR["phase_rung"]


def test_pick_rung_clamps_to_the_ladder():
    adv = advise.advisor_config({"advisor": {"no_phase_rung": 99}})
    assert advise.pick_rung(adv, None, []) == 2
    assert advise.pick_rung(adv, None, ["design"]) == 2
    low = advise.advisor_config({"advisor": {"no_phase_rung": -5}})
    assert advise.pick_rung(low, None, ["docs"]) == 0


if __name__ == "__main__":
    # The count is printed because a suite that stops early still prints a wall of
    # "ok" lines: a total is harder to skim past than a missing line.
    ran = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            ran += 1
            print(f"ok  {name}")
    print(f"all {ran} checks passed")
