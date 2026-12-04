#!/usr/bin/env python3
"""Framework-free checks for advise.py's pure helpers (no network). Run: python test_advise.py"""
import datetime
import json
import os
import subprocess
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


def _utc(*args):
    return datetime.datetime(*args, tzinfo=datetime.timezone.utc)


def _write_jsonl(path, records):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for rec in records:
            f.write(rec if isinstance(rec, str) else json.dumps(rec))
            f.write("\n")


def _assistant(cwd, ts, model="claude-opus-5-5", usage=None, effort="medium",
               session_id="s1"):
    rec = {"type": "assistant", "sessionId": session_id, "cwd": cwd,
           "timestamp": ts, "effort": effort, "message": {"model": model}}
    if usage is not None:
        rec["message"]["usage"] = usage
    return rec


def test_load_sessions_sums_columns_separately():
    tmp = tempfile.mkdtemp()
    usage = {"input_tokens": 2, "output_tokens": 100, "cache_read_input_tokens": 1000,
             "cache_creation_input_tokens": 400,
             "cache_creation": {"ephemeral_5m_input_tokens": 0,
                                "ephemeral_1h_input_tokens": 400}}
    _write_jsonl(os.path.join(tmp, "proj", "s1.jsonl"), [
        _assistant(tmp, "2026-11-30T21:17:26.235Z", usage=usage),
        _assistant(tmp, "2026-11-30T21:18:26.235Z", usage=usage),
    ])
    sessions = advise.load_sessions(tmp, _utc(2026, 1, 1))
    assert len(sessions) == 1, sessions
    s = sessions[0]
    assert s.input == 4, s.input
    assert s.output == 200, s.output
    assert s.cache_read == 2000, s.cache_read
    assert s.cache_write == 800, s.cache_write
    assert s.weighted == 2 * (2 + 100 * 5 + 1000 * 0.1 + 400 * 2.0), s.weighted
    assert s.model == "claude-opus-5-5", s.model
    assert s.effort == "medium", s.effort


def test_load_sessions_skips_garbage():
    tmp = tempfile.mkdtemp()
    _write_jsonl(os.path.join(tmp, "proj", "s1.jsonl"), [
        '{"type": "assistant", "sessionId": "s1", "cwd": "x", "timest',
        {"type": "user", "sessionId": "s1", "cwd": tmp,
         "timestamp": "2026-11-30T21:17:26.235Z", "message": {"role": "user"}},
        _assistant(tmp, "2026-11-30T21:17:26.235Z", usage=None),
        _assistant(tmp, "2026-11-30T21:18:26.235Z", model="<synthetic>",
                   usage={"input_tokens": 1, "output_tokens": 1}),
        _assistant(tmp, "2026-11-30T21:19:26.235Z",
                   usage={"input_tokens": 1, "output_tokens": 1}),
    ])
    sessions = advise.load_sessions(tmp, _utc(2026, 1, 1))
    assert len(sessions) == 1, sessions
    assert sessions[0].model == "claude-opus-5-5", sessions[0].model


def _git_commit(repo, message):
    subprocess.run(["git", "-c", "user.email=t@e.com", "-c", "user.name=T",
                    "-c", "commit.gpgsign=false", "commit", "-m", message],
                   cwd=repo, check=True, capture_output=True)


def test_phase_history_reads_git_log():
    repo = tempfile.mkdtemp()
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    path = os.path.join(repo, "CLAUDE.md")
    with open(path, "w", encoding="utf-8") as f:
        f.write("# X\n\n## Phase\nspec (since 2026-11-01)\n")
    subprocess.run(["git", "add", "CLAUDE.md"], cwd=repo, check=True,
                   capture_output=True)
    _git_commit(repo, "spec")
    with open(path, "w", encoding="utf-8") as f:
        f.write("# X\n\n## Phase\nbuilding (since 2026-11-20)\n")
    subprocess.run(["git", "add", "CLAUDE.md"], cwd=repo, check=True,
                   capture_output=True)
    _git_commit(repo, "building")

    h = advise.phase_history(repo)
    assert [p.word for p in h] == ["spec", "building"], h
    assert advise.phase_at(h, datetime.date(2026, 11, 10)).word == "spec"
    assert advise.phase_at(h, datetime.date(2026, 10, 1)) is None
    assert advise.phase_history(tempfile.mkdtemp()) == []


def _session(cwd, start, end):
    return advise.Session("s1", cwd, start, end, "claude-opus-5-5", "medium",
                          0, 0, 0, 0, 0.0)


def test_rows_join_worktree_and_reject_sibling():
    tmp = tempfile.mkdtemp()
    s = _session(os.path.join(tmp, "app"), _utc(2026, 11, 30, 10, 0),
                 _utc(2026, 11, 30, 11, 0))
    rows = [
        {"repo": "app", "ts": "2026-11-30T10:10:00Z"},
        {"repo": "app-wt1", "ts": "2026-11-30T10:20:00Z"},
        {"repo": "application", "ts": "2026-11-30T10:30:00Z"},
        {"repo": "app", "repo_path": os.path.join(tmp, "other"),
         "ts": "2026-11-30T10:40:00Z"},
        {"repo": "app", "ts": "2026-11-30T12:00:00Z"},
    ]
    assert len(advise.rows_for_session(s, rows)) == 2


def test_rework_count():
    tmp = tempfile.mkdtemp()
    s = _session(os.path.join(tmp, "app"), _utc(2026, 11, 30, 10, 0),
                 _utc(2026, 11, 30, 11, 0))
    rows = [
        {"repo": "app", "ts": "2026-11-30T10:05:00Z", "verify": "failed"},
        {"repo": "app", "ts": "2026-11-30T10:15:00Z", "verify": "passed"},
    ]
    reverts = [_utc(2026, 11, 30, 10, 30), _utc(2026, 11, 30, 12, 0)]
    assert advise.rework_count(s, rows, reverts) == 3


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
