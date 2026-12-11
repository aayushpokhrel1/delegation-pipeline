#!/usr/bin/env python3
"""Framework-free checks for delegate.py's pure helpers (no network). Run: python test_delegate.py"""
import base64
import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile

import delegate

# Hermetic by construction: no test may read the developer's real config or write their
# real ledger. Passing only on a machine with a deepseek key in the config is how two tests
# hid until CI ran on a clean box. Tests that need either set their own.
_SANDBOX = tempfile.mkdtemp()
delegate.CONFIG_PATH = os.path.join(_SANDBOX, "delegate.config.json")
delegate.LEDGER_PATH = os.path.join(_SANDBOX, "delegate-usage.jsonl")

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "scripts"))
import ensure_launcher


def test_build_user_content_text_only():
    assert delegate.build_user_content("hi", []) == "hi"
    assert delegate.build_user_content("hi", None) == "hi"


def test_build_user_content_with_images():
    c = delegate.build_user_content("look", ["data:image/png;base64,AAA"])
    assert isinstance(c, list)
    assert c[0] == {"type": "text", "text": "look"}
    assert c[1]["type"] == "image_url"
    assert c[1]["image_url"]["url"] == "data:image/png;base64,AAA"


def test_guess_mime():
    assert delegate._guess_mime("a.png") == "image/png"
    assert delegate._guess_mime("a.JPG") == "image/jpeg"
    assert delegate._guess_mime("http://x/y.webp?q=1") == "image/webp"
    assert delegate._guess_mime("noext") == "image/png"  # default


def test_load_image_local_roundtrip():
    d = tempfile.mkdtemp()
    raw = b"\x89PNG\r\n\x1a\nfake"
    with open(os.path.join(d, "t.png"), "wb") as f:
        f.write(raw)
    delegate.ROOT = d  # load_image sandboxes relative paths to ROOT
    uri = delegate.load_image("t.png")
    assert uri.startswith("data:image/png;base64,")
    assert base64.b64decode(uri.split(",", 1)[1]) == raw


def test_load_image_missing_raises():
    delegate.ROOT = tempfile.mkdtemp()
    try:
        delegate.load_image("nope.png")
    except ValueError:
        return
    raise AssertionError("expected ValueError for missing file")


def test_run_verify_handles_non_ascii_output():
    """Verify output is UTF-8; decoding it as the locale codepage used to fail (Windows cp1252)."""
    delegate.ROOT = tempfile.mkdtemp()
    script = os.path.join(delegate.ROOT, "emit.py")
    with open(script, "w", encoding="utf-8") as f:
        # U+276F (vitest's failing-file marker) encodes as e2 9d af. 0x9d is one
        # of only five bytes cp1252 cannot decode, which is what made the original
        # traceback fire. Characters like the check mark decode to mojibake
        # instead and never raise, so they do not exercise the bug.
        f.write("import sys\n"
                "sys.stdout.reconfigure(encoding='utf-8')\n"
                "sys.stdout.write('\u276f ok\\n')\n")
    ok, out = delegate.run_verify(f'"{sys.executable}" "{script}"', 30)
    assert ok, out
    assert "❯" in out, out


def test_agent_loop_survives_empty_tool_result():
    """A tool returning "" used to crash the log line ([0] on an empty splitlines())."""
    delegate.ROOT = tempfile.mkdtemp()
    with open(os.path.join(delegate.ROOT, "empty.txt"), "w"):
        pass
    replies = [
        {"choices": [{"message": {"content": "", "tool_calls": [
            {"id": "1", "function": {"name": "read_file",
                                     "arguments": '{"path": "empty.txt"}'}}]}}]},
        {"choices": [{"message": {"content": "done"}}]},
    ]
    delegate.chat_completion = lambda *a, **k: replies.pop(0)
    summary, _ = delegate.agent_loop("free", "read it", 5, 30)
    assert summary == "done", summary


def test_summarize_ledger_totals():
    rows = [
        {"ts": "2026-09-01T10:00:00Z", "backend": "deepseek", "model": "deepseek-chat",
         "repo": "alpha", "prompt": 100, "completion": 50, "total": 150, "calls": 2,
         "verify": "failed", "commit": "abc1234"},
        {"ts": "2026-09-15T10:00:00Z", "backend": "free", "model": "auto/coding",
         "repo": "alpha", "prompt": 200, "completion": 100, "total": 300, "calls": 3,
         "verify": "passed", "commit": "skipped"},
        {"ts": "2026-09-27T10:00:00Z", "backend": "free", "repo": "beta",
         "prompt": 400, "completion": 200, "total": 600, "calls": 4,
         "verify": None, "commit": None},
    ]
    s = delegate.summarize_ledger(rows)
    assert s["runs"] == 3
    assert s["total"] == 1050
    assert s["prompt"] == 700
    assert s["completion"] == 350
    assert s["calls"] == 9
    assert s["first"] == "2026-09-01T10:00:00Z"
    assert s["last"] == "2026-09-27T10:00:00Z"
    assert s["verify_failed"] == 1
    assert s["commits"] == 1
    assert s["by_backend"]["deepseek"] == {"runs": 1, "total": 150}
    assert s["by_backend"]["free"] == {"runs": 2, "total": 900}
    assert s["by_repo"]["alpha"] == {"runs": 2, "total": 450}
    assert s["by_repo"]["beta"] == {"runs": 1, "total": 600}
    assert s["by_month"]["2026-09"] == {"runs": 3, "total": 1050}
    assert s["by_model"]["unknown"] == {"runs": 1, "total": 600}
    assert s["by_model"]["deepseek-chat"] == {"runs": 1, "total": 150}
    assert s["by_model"]["auto/coding"] == {"runs": 1, "total": 300}
    assert s["avoided"] == round(1050 * (1 - delegate.REVIEW_RATIO))
    assert s["worker_usd"] == 150 / 1e6 * delegate.WORKER_PRICE_PER_MTOK["deepseek"]


def test_attempt_entry_records_repo_path():
    """The ledger keeps the full repo path, not just the basename: two checkouts of
    the same repo name are otherwise indistinguishable when history is joined."""
    import time

    class _Err:
        usage = {}
        edits = 0

        def __str__(self):
            return "boom"

    row = delegate._attempt_entry("free", {"model": "m"}, _Err(), time.monotonic())
    assert row["repo_path"] == delegate.ROOT, row


def test_summarize_ledger_empty():
    s = delegate.summarize_ledger([])
    assert s["runs"] == 0
    assert s["total"] == 0
    assert s["first"] is None
    assert s["last"] is None


def test_record_run_roundtrip():
    original = delegate.LEDGER_PATH
    try:
        d = tempfile.mkdtemp()
        delegate.LEDGER_PATH = os.path.join(d, "sub", "usage.jsonl")
        e1 = {"ts": "2026-09-01T10:00:00Z", "backend": "free", "total": 10}
        e2 = {"ts": "2026-09-02T10:00:00Z", "backend": "deepseek", "total": 20}
        assert delegate.record_run(e1) is True
        assert delegate.record_run(e2) is True
        with open(delegate.LEDGER_PATH, "r", encoding="utf-8") as f:
            lines = f.read().splitlines()
        assert len(lines) == 2, lines
        assert json.loads(lines[0]) == e1
        assert json.loads(lines[1]) == e2
    finally:
        delegate.LEDGER_PATH = original


def test_stats_markdown_omits_repo_names():
    rows = [
        {"ts": "2026-09-01T10:00:00Z", "backend": "deepseek", "model": "deepseek-chat",
         "repo": "secret-client-repo", "prompt": 100, "completion": 50, "total": 150,
         "calls": 2},
        {"ts": "2026-09-15T10:00:00Z", "backend": "free", "model": "auto/coding",
         "repo": "another-private-thing", "prompt": 200, "completion": 100, "total": 300,
         "calls": 3},
        {"ts": "2026-09-27T10:00:00Z", "backend": "free", "model": "auto/coding",
         "repo": "another-private-thing", "prompt": 400, "completion": 200, "total": 600,
         "calls": 4},
    ]
    s = delegate.summarize_ledger(rows)
    md = delegate.stats_markdown(s)
    assert "secret-client-repo" not in md
    assert "another-private-thing" not in md
    assert "2 repos" in md, md
    assert "deepseek" in md
    assert "free" in md
    assert "### Measured impact" in md


def test_stats_markdown_handles_empty_totals():
    rows = [
        {"ts": "2026-09-01T10:00:00Z", "backend": "free", "model": "auto/coding",
         "repo": "alpha", "prompt": 0, "completion": 0, "total": 0, "calls": 0},
        {"ts": "2026-09-02T10:00:00Z", "backend": "deepseek", "model": "deepseek-chat",
         "repo": "beta", "prompt": 0, "completion": 0, "total": 0, "calls": 0},
    ]
    md = delegate.stats_markdown(delegate.summarize_ledger(rows))
    assert "| Metric | Value |" in md
    assert "```" not in md  # both fenced blocks are skipped when total is 0


def test_replace_stats_region_idempotent():
    text = ("# Title\n\n" + delegate.START_MARKER + "\n\nold\n\n"
            + delegate.END_MARKER + "\n\n## Next\n")
    once = delegate.replace_stats_region(text, "BLOCK")
    twice = delegate.replace_stats_region(once, "BLOCK")
    assert once == twice
    assert once.count("BLOCK") == 1
    assert "old" not in once
    assert "## Next" in once
    assert delegate.replace_stats_region("# no markers here\n", "BLOCK") is None
    reversed_text = (delegate.END_MARKER + "\n\n" + delegate.START_MARKER + "\n")
    assert delegate.replace_stats_region(reversed_text, "BLOCK") is None


def test_bar_clamps():
    bars = [delegate._bar(0), delegate._bar(1), delegate._bar(2.5), delegate._bar(-1)]
    assert len({len(b) for b in bars}) == 1
    assert delegate._bar(1) == "\u2588" * 20
    assert "\u2588" not in delegate._bar(0)
    assert delegate._bar(None) == delegate._bar(0)


def test_write_snapshot_strips_repo_names():
    d = tempfile.mkdtemp()
    os.mkdir(os.path.join(d, "bench"))
    path = os.path.join(d, "bench", "ledger-snapshot.jsonl")
    rows = [
        {"ts": "2026-09-15T10:00:00Z", "backend": "free", "model": "auto/coding",
         "repo": "private-repo-two", "prompt": 200, "completion": 100, "total": 300,
         "calls": 3},
        {"ts": "2026-09-01T10:00:00Z", "backend": "deepseek", "model": "deepseek-chat",
         "repo": "private-repo-one", "prompt": 100, "completion": 50, "total": 150,
         "calls": 2},
        {"ts": "2026-09-27T10:00:00Z", "backend": "free", "model": "auto/coding",
         "repo": "private-repo-three", "prompt": 400, "completion": 200, "total": 600,
         "calls": 4},
    ]
    count = delegate.write_snapshot(rows, path)
    assert count == 3, count
    with open(path, "r", encoding="utf-8") as f:
        text = f.read()
    lines = text.splitlines()
    assert len(lines) == 3, lines
    for name in ("private-repo-one", "private-repo-two", "private-repo-three"):
        assert name not in text, name
    parsed = [json.loads(line) for line in lines]
    for row in parsed:
        assert "repo" not in row, row
    # Every other field survives unchanged.
    by_ts = {row["ts"]: row for row in parsed}
    for original in rows:
        expected = {k: v for k, v in original.items() if k != "repo"}
        assert by_ts[original["ts"]] == expected, original
    # Oldest ts first, even though the rows were passed out of order.
    assert [row["ts"] for row in parsed] == [
        "2026-09-01T10:00:00Z", "2026-09-15T10:00:00Z", "2026-09-27T10:00:00Z"]


def test_write_snapshot_strips_repo_path():
    d = tempfile.mkdtemp()
    os.mkdir(os.path.join(d, "bench"))
    path = os.path.join(d, "bench", "ledger-snapshot.jsonl")
    rows = [
        {"ts": "2026-09-15T10:00:00Z", "backend": "free", "model": "auto/coding",
         "repo": "private-repo-two", "repo_path": "/home/someone/private-repo-two",
         "prompt": 200, "completion": 100, "total": 300, "calls": 3},
        {"ts": "2026-09-01T10:00:00Z", "backend": "deepseek", "model": "deepseek-chat",
         "repo": "private-repo-one", "repo_path": "/home/someone/private-repo-one",
         "prompt": 100, "completion": 50, "total": 150, "calls": 2},
    ]
    assert delegate.write_snapshot(rows, path) == 2
    with open(path, "r", encoding="utf-8") as f:
        text = f.read()
    assert "repo_path" not in text, text
    for row in rows:
        assert row["repo_path"] not in text, text
    parsed = [json.loads(line) for line in text.splitlines()]
    for row in parsed:
        assert "repo_path" not in row, row


def test_write_snapshot_skips_missing_dir():
    d = tempfile.mkdtemp()
    path = os.path.join(d, "no-such-dir", "ledger-snapshot.jsonl")
    rows = [{"ts": "2026-09-01T10:00:00Z", "backend": "free", "total": 10}]
    assert delegate.write_snapshot(rows, path) is None
    assert not os.path.exists(path)
    assert not os.path.exists(os.path.dirname(path))


def test_snapshot_roundtrips_through_summarize():
    d = tempfile.mkdtemp()
    os.mkdir(os.path.join(d, "bench"))
    path = os.path.join(d, "bench", "ledger-snapshot.jsonl")
    rows = [
        {"ts": "2026-09-01T10:00:00Z", "backend": "deepseek", "model": "deepseek-chat",
         "repo": "alpha", "prompt": 100, "completion": 50, "total": 150, "calls": 2},
        {"ts": "2026-09-15T10:00:00Z", "backend": "free", "model": "auto/coding",
         "repo": "beta", "prompt": 200, "completion": 100, "total": 300, "calls": 3},
    ]
    assert delegate.write_snapshot(rows, path) == 2
    with open(path, "r", encoding="utf-8") as f:
        written_rows = [json.loads(line) for line in f if line.strip()]
    assert (delegate.summarize_ledger(written_rows)["total"]
            == delegate.summarize_ledger(rows)["total"])
    assert list(delegate.summarize_ledger(written_rows)["by_repo"]) == ["unknown"]


def test_stats_markdown_publishes_range():
    rows = [
        {"ts": "2026-09-01T10:00:00Z", "backend": "deepseek", "model": "deepseek-chat",
         "repo": "alpha", "prompt": 100, "completion": 50, "total": 150, "calls": 2},
    ]
    md = delegate.stats_markdown(delegate.summarize_ledger(rows))
    assert str(delegate.BENCH_SAVINGS_MIN) in md, md
    assert str(delegate.BENCH_SAVINGS_MAX) in md, md
    assert f"median of {delegate.BENCH_TASK_COUNT} benchmark tasks" in md, md
    assert "bench/ledger-snapshot.jsonl" in md, md
    assert "python delegate.py --stats --ledger bench/ledger-snapshot.jsonl" in md, md


def test_task_installers_register_a_windowless_action():
    """A task action of powershell.exe or a .cmd flashes a console window on the desktop
    every time it fires, because Task Scheduler creates the console for a task running as
    the logged-on user before -WindowStyle Hidden is applied. Both installers must go
    through run-hidden.vbs instead. This is a test rather than a comment because the
    comment was already there, in the form of -WindowStyle Hidden, and read as if it
    worked."""
    here = os.path.dirname(os.path.abspath(__file__))
    for name in ("install-autostart.ps1", "install-stats-task.ps1"):
        path = os.path.join(here, "scripts", name)
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
        assert 'New-ScheduledTaskAction -Execute "wscript.exe"' in text, name
        assert "run-hidden.vbs" in text, name
        assert '-Execute "powershell.exe"' not in text, name
    launcher = os.path.join(here, "scripts", "run-hidden.vbs")
    with open(launcher, "r", encoding="utf-8") as f:
        vbs = f.read()
    # Window style 0, and Wait=True so the task still records the child's exit code.
    assert "sh.Run(cmd, 0, True)" in vbs


def test_bench_constants_match_results_file():
    here = os.path.dirname(os.path.abspath(__file__))
    path = os.path.join(here, "bench", "RESULTS.md")
    with open(path, "r", encoding="utf-8") as f:
        lines = f.read().splitlines()

    savings = []
    medians_savings = None
    for line in lines:
        if line.startswith("Medians:"):
            for token in line.split():
                if token.startswith("savings="):
                    medians_savings = float(token.split("=", 1)[1].rstrip("%"))
        # A task row is: | id | tier | inline ok | worker ok | T_do | T_review | savings | T_worker |
        # Strip the empty edges a Markdown row leaves behind before indexing.
        fields = [f.strip() for f in line.strip().strip("|").split("|")]
        if len(fields) != 8 or not fields[4].isdigit():
            continue  # header, separator, or prose
        if fields[6] == "-":
            # Worker failed, so the task is deliberately unscored. Collect it as a
            # task row anyway, so the count check below fails with a clear message
            # instead of float() raising on "-".
            savings.append(None)
            continue
        savings.append(float(fields[6]))

    unscored = savings.count(None)
    assert not unscored, (
        f"bench/RESULTS.md has {unscored} unscored task row(s): the worker failed "
        f"{unscored} of {len(savings)} tasks, so this run must not be used to set "
        "REVIEW_RATIO. Re-run the benchmark until every task completes.")

    assert len(savings) == delegate.BENCH_TASK_COUNT, (
        f"bench/RESULTS.md has {len(savings)} task rows but BENCH_TASK_COUNT is "
        f"{delegate.BENCH_TASK_COUNT}; update BENCH_TASK_COUNT in delegate.py "
        "(0 rows usually means the results table gained or lost a column, so the "
        "8-field row check above needs updating too)")
    assert min(savings) == delegate.BENCH_SAVINGS_MIN, (
        f"bench/RESULTS.md minimum savings is {min(savings)} but BENCH_SAVINGS_MIN is "
        f"{delegate.BENCH_SAVINGS_MIN}; update BENCH_SAVINGS_MIN in delegate.py")
    assert max(savings) == delegate.BENCH_SAVINGS_MAX, (
        f"bench/RESULTS.md maximum savings is {max(savings)} but BENCH_SAVINGS_MAX is "
        f"{delegate.BENCH_SAVINGS_MAX}; update BENCH_SAVINGS_MAX in delegate.py")
    expected_median = round((1 - delegate.REVIEW_RATIO) * 100, 1)
    assert medians_savings == expected_median, (
        f"bench/RESULTS.md Medians savings is {medians_savings} but REVIEW_RATIO gives "
        f"{expected_median}; update REVIEW_RATIO in delegate.py")


def test_resolve_positionals_treats_a_lone_argument_as_the_task():
    known = {"free": {}, "deepseek": {}}
    # The regression: `delegate "<task>"` used to die with
    # "Unknown backend '<the whole task text>'".
    # The default is deepseek (free passed verify 0 of 13 times in 2026-12; see
    # DEFAULT_BACKEND).
    assert delegate.resolve_positionals("add type hints to utils.py", None, known) == (
        "deepseek", "add type hints to utils.py")
    # An explicit backend is still honoured, free included.
    assert delegate.resolve_positionals("free", "do a thing", known) == (
        "free", "do a thing")
    assert delegate.resolve_positionals("deepseek", "do a thing", known) == (
        "deepseek", "do a thing")
    # Nothing at all: default tier, no task (main() then reports the missing task).
    assert delegate.resolve_positionals(None, None, known) == ("deepseek", None)
    # A bare backend name with no task must NOT become the task.
    assert delegate.resolve_positionals("free", None, known) == ("free", None)


def test_resolve_positionals_honours_a_configured_default_backend():
    # Someone with one remote key and no local gateway sets default_backend, so
    # the no-backend form the skills use stops aiming at an absent `free`.
    known = {"free": {}, "openrouter": {}}
    assert delegate.resolve_positionals(
        "add type hints", None, known, "openrouter") == (
        "openrouter", "add type hints")
    assert delegate.resolve_positionals(None, None, known, "openrouter") == (
        "openrouter", None)
    # An explicit backend still wins over the configured default.
    assert delegate.resolve_positionals("free", "do a thing", known, "openrouter") == (
        "free", "do a thing")


def test_fallback_for_picks_the_configured_hop():
    # The hop needs a usable credential now, or it is not offered at all; see
    # test_fallback_skips_uncredentialed_hop for the other half of that rule.
    cfg = {"backends": {"free": {}, "deepseek": {"api_key": "sk-test"}}}
    assert delegate.fallback_for("free", cfg) == "deepseek"
    # No hop defined for a paid tier: it is already the escalation target.
    assert delegate.fallback_for("deepseek", cfg) is None


def test_fallback_for_declines_when_model_pinned():
    cfg = {"backends": {"free": {}, "deepseek": {}}}
    # A pinned model id belongs to one backend; carrying it over would 404.
    assert delegate.fallback_for("free", cfg, model_override="auto/coding") is None


def test_fallback_for_declines_when_hop_not_configured():
    assert delegate.fallback_for("free", {"backends": {"free": {}}}) is None


def test_summarize_ledger_excludes_failed_attempts():
    rows = [
        {"ts": "2026-10-01T10:00:00Z", "backend": "free", "model": "auto/coding",
         "repo": "alpha", "prompt": 10, "completion": 5, "total": 15, "calls": 1,
         "ok": False, "escalated_to": "deepseek"},
        {"ts": "2026-10-01T10:01:00Z", "backend": "deepseek", "model": "deepseek-chat",
         "repo": "alpha", "prompt": 100, "completion": 50, "total": 150, "calls": 2,
         "ok": True, "escalated_from": "free"},
    ]
    s = delegate.summarize_ledger(rows)
    # The failed attempt's tokens bought nothing, so they are not an offload.
    assert s["runs"] == 1, s["runs"]
    assert s["total"] == 150, s["total"]
    assert s["failed_attempts"] == 1, s["failed_attempts"]
    assert s["attempts_by_backend"]["free"] == {"failed": 1, "escalated": 1}
    assert "free" not in s["by_backend"], s["by_backend"]


def test_summarize_ledger_treats_missing_ok_as_success():
    # Rows written before the "ok" field existed must keep counting as runs.
    rows = [{"ts": "2026-09-01T10:00:00Z", "backend": "deepseek", "total": 150}]
    s = delegate.summarize_ledger(rows)
    assert s["runs"] == 1, s["runs"]
    assert s["failed_attempts"] == 0, s["failed_attempts"]


def test_snapshot_drops_provider_error_text():
    import tempfile
    rows = [{"ts": "2026-10-01T10:00:00Z", "backend": "free", "total": 0, "ok": False,
             "repo": "secret-project", "error": "HTTP 502: gateway at 10.0.0.5 said no"}]
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "snap.jsonl")
        assert delegate.write_snapshot(rows, path) == 1
        with open(path, encoding="utf-8") as f:
            text = f.read()
    assert "secret-project" not in text, text
    assert "10.0.0.5" not in text, text
    assert '"ok": false' in text, text


def test_bench_never_scores_a_failed_worker():
    """The bug this guards: a failed worker leaves an empty diff, an empty diff is
    cheap to review, and a cheap review used to score as HIGH savings -- so the
    published headline rose as the worker got worse."""
    import tempfile
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "bench"))
    import run_bench

    # A failed worker has no review tokens, so it must not produce a savings number.
    assert run_bench.savings_pct(1000, 0) is None
    assert run_bench.savings_pct(1000, 100) == 90.0

    rows = [
        {"id": "good", "tier": "mechanical", "t_do": 1000, "t_review": 100,
         "t_worker": 500, "inline_ok": True, "worker_ok": True, "error": None,
         "savings": 90.0},
        {"id": "bad", "tier": "substantial", "t_do": 1000, "t_review": 0,
         "t_worker": 0, "inline_ok": True, "worker_ok": False,
         "error": "worker did not complete; not scored", "savings": None},
    ]
    medians = {"t_do": 1000, "t_review": 100, "t_worker": 500,
               "savings": round(run_bench.median([r["savings"] for r in rows]), 1)}
    # The failed task must not drag the median, in either direction.
    assert medians["savings"] == 90.0, medians

    class _Args:
        baseline = "deepseek"
        worker = "free"

    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "RESULTS.md")
        run_bench.write_results(path, _Args(), rows, medians, 500, "now")
        with open(path, encoding="utf-8") as f:
            text = f.read()
    assert "Worker completed 1 of 2 tasks" in text, text
    assert "never counted as a saving" in text, text
    assert "90.0% over 1/2 completed" in text, text


def test_ensure_launcher_creates_when_missing():
    with tempfile.TemporaryDirectory() as root:
        with tempfile.TemporaryDirectory() as bin_dir:
            target = os.path.join(root, "delegate.py")
            with open(target, "w", encoding="utf-8") as f:
                f.write("# payload\n")
            assert ensure_launcher.ensure(bin_dir, root) == "created"
            launcher = os.path.join(bin_dir, "delegate")
            assert os.path.exists(launcher)
            with open(launcher, "r", encoding="utf-8") as f:
                text = f.read()
            assert ensure_launcher.launcher_target(text) == target.replace("\\", "/")


def test_ensure_launcher_keeps_live_checkout():
    with tempfile.TemporaryDirectory() as root:
        with tempfile.TemporaryDirectory() as other:
            with tempfile.TemporaryDirectory() as bin_dir:
                live = os.path.join(other, "delegate.py")
                with open(live, "w", encoding="utf-8") as f:
                    f.write("# live\n")
                launcher = os.path.join(bin_dir, "delegate")
                original = ('#!/usr/bin/env bash\n'
                            'exec "%s" "%s" "$@"\n'
                            % (sys.executable, live.replace("\\", "/")))
                # newline="" so Windows does not translate \n to \r\n: the byte-for-byte
                # comparison below is the point of this test, and a real launcher must be
                # LF-only anyway or Git Bash rejects the shebang.
                with open(launcher, "w", encoding="utf-8", newline="") as f:
                    f.write(original)
                with open(os.path.join(root, "delegate.py"), "w", encoding="utf-8") as f:
                    f.write("# payload\n")
                assert ensure_launcher.ensure(bin_dir, root) == "kept"
                with open(launcher, "rb") as f:
                    assert f.read() == original.encode("utf-8")


def test_ensure_launcher_refreshes_stale():
    with tempfile.TemporaryDirectory() as root:
        with tempfile.TemporaryDirectory() as bin_dir:
            launcher = os.path.join(bin_dir, "delegate")
            stale = os.path.join(bin_dir, "gone", "delegate.py")
            with open(launcher, "w", encoding="utf-8") as f:
                f.write('#!/usr/bin/env bash\n'
                        'exec "%s" "%s" "$@"\n'
                        % (sys.executable, stale.replace("\\", "/")))
            target = os.path.join(root, "delegate.py")
            with open(target, "w", encoding="utf-8") as f:
                f.write("# payload\n")
            assert ensure_launcher.ensure(bin_dir, root) == "refreshed"
            with open(launcher, "r", encoding="utf-8") as f:
                text = f.read()
            assert ensure_launcher.launcher_target(text) == target.replace("\\", "/")


def test_ensure_launcher_keeps_msys_checkout():
    # install.sh under Git Bash writes /c/Users/... targets. Those must not read as stale,
    # or the hook repoints a live developer checkout at the plugin's cached copy.
    if os.name != "nt":
        return
    with tempfile.TemporaryDirectory() as root:
        with tempfile.TemporaryDirectory() as other:
            with tempfile.TemporaryDirectory() as bin_dir:
                live = os.path.join(other, "delegate.py")
                with open(live, "w", encoding="utf-8") as f:
                    f.write("# live\n")
                drive, rest = os.path.splitdrive(live)
                msys = "/%s%s" % (drive[0].lower(), rest.replace("\\", "/"))
                assert ensure_launcher.target_exists(msys), msys
                launcher = os.path.join(bin_dir, "delegate")
                with open(launcher, "w", encoding="utf-8", newline="") as f:
                    f.write('#!/usr/bin/env bash\nexec "python" "%s" "$@"\n' % msys)
                with open(os.path.join(root, "delegate.py"), "w", encoding="utf-8") as f:
                    f.write("# payload\n")
                assert ensure_launcher.ensure(bin_dir, root) == "kept"


def test_ensure_launcher_no_payload_is_noop():
    with tempfile.TemporaryDirectory() as root:
        with tempfile.TemporaryDirectory() as bin_dir:
            assert ensure_launcher.ensure(bin_dir, root) == "kept"
            assert not os.path.exists(os.path.join(bin_dir, "delegate"))


def test_backend_has_credential_local_is_keyless():
    cfg = json.loads(json.dumps(delegate.DEFAULT_CONFIG))
    # A local gateway needs no key, so `free` is usable with nothing set.
    assert delegate.backend_has_credential(cfg, "free") is True


def test_backend_has_credential_remote_needs_key():
    cfg = json.loads(json.dumps(delegate.DEFAULT_CONFIG))
    _saved = os.environ.pop("DEEPSEEK_API_KEY", None)
    try:
        assert delegate.backend_has_credential(cfg, "deepseek") is False
        os.environ["DEEPSEEK_API_KEY"] = "sk-test"
        assert delegate.backend_has_credential(cfg, "deepseek") is True
    finally:
        os.environ.pop("DEEPSEEK_API_KEY", None)
        if _saved is not None:
            os.environ["DEEPSEEK_API_KEY"] = _saved


def test_fallback_skips_uncredentialed_hop():
    cfg = json.loads(json.dumps(delegate.DEFAULT_CONFIG))
    _saved = os.environ.pop("DEEPSEEK_API_KEY", None)
    try:
        # No key on this machine: the hop is not offered, so the run dies with the
        # cold-start guidance instead of demanding a DeepSeek key.
        assert delegate.fallback_for("free", cfg) is None
        os.environ["DEEPSEEK_API_KEY"] = "sk-test"
        assert delegate.fallback_for("free", cfg) == "deepseek"
    finally:
        os.environ.pop("DEEPSEEK_API_KEY", None)
        if _saved is not None:
            os.environ["DEEPSEEK_API_KEY"] = _saved


def test_no_doc_calls_the_free_tier_unlimited():
    """The `free` tier has no spend cap, which is not the same as unlimited: its pool
    drains under sustained load and the whole escalation chain exists because of that.

    Asserted because on 2026-11-04 three shipped instruction files called it "unlimited"
    while the README two directories over documented the opposite, and a skill is live
    guidance in every session rather than prose someone might read. The optimistic
    adjective is the one duplication drifts toward, so pin it instead of asking future
    readers to be careful. Say "no spend cap" if that is what you mean.

    The scan is per-line, so an allowed "not unlimited" has to sit on one line; if this
    trips on a correct sentence, rewrap the sentence rather than loosening the check."""
    import glob
    offenders = []
    for path in (glob.glob("*.md") + glob.glob("skills/*/SKILL.md")
                 + glob.glob("commands/*.md") + glob.glob("bench/*.md")):
        with open(path, encoding="utf-8") as f:
            for n, line in enumerate(f, 1):
                low = line.lower()
                if "unlimited" in low and "not unlimited" not in low:
                    offenders.append("%s:%d: %s" % (path, n, line.strip()))
    assert not offenders, "the free tier is not unlimited: " + "; ".join(offenders)


def test_cold_start_help_is_the_setup_guide_for_a_first_run():
    """This text is the only setup instructions a newcomer reads, because a first run
    fails before they have found the README. So it is asserted, not trusted: every exit
    needs its own name, and a tier mentioned without a URL or env var is a dead end.

    It also has to keep OmniRoute (the local `free` gateway) and OpenRouter (a remote
    backend) distinguishable. They are one letter apart, `free`'s model ids read
    `openrouter/...` because OmniRoute routes through it, and conflating them sends
    someone installing Node to solve a missing API key."""
    cfg = json.loads(json.dumps(delegate.DEFAULT_CONFIG))
    help_text = delegate.cold_start_help(cfg, "free")
    # The recommended tier leads, with a way to get a key.
    assert "deepseek" in help_text, help_text
    assert "platform.deepseek.com" in help_text, help_text
    assert "DEEPSEEK_API_KEY" in help_text, help_text
    # The $0 exits, each with a signup URL.
    assert "omniroute" in help_text, help_text
    assert "openrouter.ai/keys" in help_text, help_text
    assert "build.nvidia.com" in help_text, help_text
    # OmniRoute is named as the local gateway, so it cannot read as OpenRouter.
    assert "OmniRoute" in help_text and "LOCAL" in help_text, help_text
    # And how to make the choice stick, since the skills name no backend.
    assert "default_backend" in help_text, help_text
    assert delegate.CONFIG_PATH in help_text, help_text


def test_cold_start_help_empty_for_remote_backend():
    cfg = json.loads(json.dumps(delegate.DEFAULT_CONFIG))
    assert delegate.cold_start_help(cfg, "deepseek") == ""


@contextlib.contextmanager
def _temp_repo_dir():
    """A temp dir for a git repo, whose cleanup is allowed to fail.

    `git init` leaves read-only files under `.git`, and on Windows git can keep a
    handle open past the end of the test. Python 3.14's cleanup raises on both
    (`WinError 32` in use, `WinError 5` denied) from the context manager's exit,
    so the exception lands AFTER every assertion has already passed and takes the
    whole run down with it: on 2026-10-31 the suite stopped at 35 of 52 checks
    with nothing actually broken. A leaked temp dir is the OS's problem to sweep;
    a suite that cannot report its own result is ours.

    Not TemporaryDirectory(ignore_cleanup_errors=True): that flag is 3.10+, and on
    3.10 under Windows its cleanup recursed until RecursionError. rmtree with
    ignore_errors never raises on any version, and CI runs the 3.8 floor.
    """
    d = tempfile.mkdtemp()
    try:
        yield d
    finally:
        shutil.rmtree(d, ignore_errors=True)


def _init_temp_repo(d):
    """git init `d` with a local identity and signing off, so the tests below can
    commit on a machine with no global git config."""
    for cmd in (["git", "init"],
                ["git", "config", "user.email", "worker@example.com"],
                ["git", "config", "user.name", "Delegate Test"],
                ["git", "config", "commit.gpgsign", "false"]):
        subprocess.run(cmd, cwd=d, capture_output=True, encoding="utf-8",
                       errors="replace", check=True)


def _git(d, *args):
    return subprocess.run(["git"] + list(args), cwd=d, capture_output=True,
                          encoding="utf-8", errors="replace")


def test_agent_loop_records_edited_paths():
    """The other half of the commit boundary: git_commit can only stage what the worker
    touched if agent_loop actually records it. The set is passed in, not returned, so the
    caller still has the paths when agent_loop raises."""
    original_root = delegate.ROOT
    original_chat = delegate.chat_completion
    try:
        delegate.ROOT = tempfile.mkdtemp()
        replies = [
            {"choices": [{"message": {"content": "", "tool_calls": [
                {"id": "1", "function": {"name": "write_file",
                                         "arguments": '{"path": "src/new.py", '
                                                      '"content": "x = 1\\n"}'}}]}}]},
            {"choices": [{"message": {"content": "done"}}]},
        ]
        delegate.chat_completion = lambda *a, **k: replies.pop(0)
        edited = set()
        summary, _ = delegate.agent_loop("free", "write it", 5, 30, edited_paths=edited)
        assert summary == "done", summary
        assert edited == {"src/new.py"}, edited
    finally:
        delegate.ROOT = original_root
        delegate.chat_completion = original_chat


def test_git_commit_only_stages_the_workers_paths():
    """The bug this guards: git_commit used `git add -A`, so a task commit swept in
    the user's unrelated in-progress edits and untracked scratch files."""
    original_root = delegate.ROOT
    with _temp_repo_dir() as d:
        try:
            _init_temp_repo(d)
            for name in ("worker.txt", "unrelated.txt"):
                with open(os.path.join(d, name), "w", encoding="utf-8") as f:
                    f.write("initial\n")
            assert _git(d, "add", "-A").returncode == 0
            assert _git(d, "commit", "-m", "initial").returncode == 0

            # Dirty the tree the way a real session does.
            with open(os.path.join(d, "worker.txt"), "w", encoding="utf-8") as f:
                f.write("worker change\n")
            with open(os.path.join(d, "unrelated.txt"), "w", encoding="utf-8") as f:
                f.write("user work in progress\n")
            with open(os.path.join(d, "scratch.txt"), "w", encoding="utf-8") as f:
                f.write("scratch\n")
            with open(os.path.join(d, "brief3.md"), "w", encoding="utf-8") as f:
                f.write("scratch brief\n")
            with open(os.path.join(d, ".gitignore"), "w", encoding="utf-8") as f:
                f.write("ignored.txt\n")
            with open(os.path.join(d, "ignored.txt"), "w", encoding="utf-8") as f:
                f.write("ignored\n")

            delegate.ROOT = d
            ok, info = delegate.git_commit("worker change", ["worker.txt", "ignored.txt"])
            assert ok is True, info

            shown = _git(d, "show", "--pretty=format:", "--name-only", "HEAD").stdout
            assert "worker.txt" in shown, shown
            assert "unrelated.txt" not in shown, shown
            assert "scratch.txt" not in shown, shown
            assert "ignored.txt" not in shown, shown

            # The user's unrelated work survived untouched.
            status = _git(d, "status", "--porcelain").stdout
            assert "unrelated.txt" in status, status
            assert "scratch.txt" in status, status
        finally:
            delegate.ROOT = original_root


def test_git_commit_with_no_paths_is_a_noop():
    original_root = delegate.ROOT
    with _temp_repo_dir() as d:
        try:
            _init_temp_repo(d)
            with open(os.path.join(d, "unrelated.txt"), "w", encoding="utf-8") as f:
                f.write("initial\n")
            assert _git(d, "add", "-A").returncode == 0
            assert _git(d, "commit", "-m", "initial").returncode == 0
            with open(os.path.join(d, "unrelated.txt"), "w", encoding="utf-8") as f:
                f.write("user work in progress\n")

            delegate.ROOT = d
            before = _git(d, "rev-parse", "HEAD").stdout.strip()
            ok, info = delegate.git_commit("nothing", [])
            assert ok is False, info
            after = _git(d, "rev-parse", "HEAD").stdout.strip()
            assert after == before, (before, after)
        finally:
            delegate.ROOT = original_root


def _run_main(argv, agent_result, verify_calls, cfg=None):
    """Drive delegate.main() with a stubbed worker. Returns (exit_code, stdout).

    `agent_result` is the (summary, usage) tuple to return, or a callable taking
    (*a, **k) for a stub that needs to act or fail. `cfg` replaces load_config.
    """
    import contextlib
    import io

    saved = (sys.argv, delegate.agent_loop, delegate.run_verify,
             delegate.record_run, delegate.LEDGER_PATH, delegate.load_config)
    if cfg is None:
        # Never fall through to the real ~/.claude/delegate.config.json: these tests
        # passed on a machine with a deepseek key there and exited 1 in CI, which has
        # none. Built-in defaults plus a dummy key for every remote backend.
        cfg = json.loads(json.dumps(delegate.DEFAULT_CONFIG))
        for b in cfg["backends"].values():
            b["api_key"] = "sk-test"
    out = io.StringIO()
    try:
        sys.argv = argv
        delegate.load_config = lambda: cfg
        delegate.agent_loop = (agent_result if callable(agent_result)
                               else lambda *a, **k: agent_result)
        # Records that verify ran at all; the point of the test is that it must not.
        def _verify(cmd, timeout):
            verify_calls.append(cmd)
            return True, ""
        delegate.run_verify = _verify
        delegate.record_run = lambda entry: True
        code = 0
        try:
            with contextlib.redirect_stdout(out):
                delegate.main()
        except SystemExit as e:
            code = e.code or 0
        return code, out.getvalue()
    finally:
        (sys.argv, delegate.agent_loop, delegate.run_verify,
         delegate.record_run, delegate.LEDGER_PATH, delegate.load_config) = saved


def _row(ts, backend, ok=True):
    return {"ts": ts, "backend": backend, "ok": ok, "total": 10, "model": "m"}


def test_recent_health_flags_a_tier_the_fallback_is_hiding():
    """The free gateway died on 2026-10-15 and stayed dead six days because every
    run still succeeded on the paid tier. This is the signal that was missing."""
    rows = [_row(f"2026-10-15T{h:02d}:00:00Z", "free", ok=False) for h in range(8)]
    rows += [_row(f"2026-10-15T{h:02d}:30:00Z", "deepseek") for h in range(8)]
    sick = delegate.recent_health(rows)
    assert sick == {"free": (8, 8)}, sick
    assert "deepseek" not in sick, "the tier absorbing the work is fine"


def test_recent_health_goes_quiet_once_a_tier_recovers():
    """All-time rates keep crying after a fixed outage, which teaches you to
    ignore them. Only the recent window counts."""
    rows = [_row(f"2026-10-15T{h:02d}:00:00Z", "free", ok=False) for h in range(10)]
    rows += [_row(f"2026-10-20T{h:02d}:00:00Z", "free") for h in range(20)]
    assert delegate.recent_health(rows) == {}, "recovered tier must not warn"


def test_recent_health_stays_silent_without_enough_signal():
    rows = [_row("2026-10-15T01:00:00Z", "free", ok=False),
            _row("2026-10-15T02:00:00Z", "free", ok=False)]
    assert delegate.recent_health(rows) == {}, "2 attempts is not a diagnosis"


def test_rollback_restores_a_modified_file():
    delegate.ROOT = tempfile.mkdtemp()
    target = os.path.join(delegate.ROOT, "keep.py")
    with open(target, "w", encoding="utf-8") as f:
        f.write("original\n")

    delegate.start_journal()
    delegate.tool_edit_file("keep.py", "original", "worker wrote this")
    with open(target, encoding="utf-8") as f:
        assert f.read() == "worker wrote this\n", "edit should have applied"

    restored, failures = delegate.rollback_journal()
    assert (restored, failures) == (1, []), (restored, failures)
    with open(target, encoding="utf-8") as f:
        assert f.read() == "original\n", "rollback must restore the original bytes"


def test_rollback_deletes_a_file_the_worker_created():
    delegate.ROOT = tempfile.mkdtemp()
    delegate.start_journal()
    delegate.tool_write_file("new/made_up.py", "brand new\n")
    created = os.path.join(delegate.ROOT, "new", "made_up.py")
    assert os.path.exists(created)

    restored, failures = delegate.rollback_journal()
    assert (restored, failures) == (1, []), (restored, failures)
    assert not os.path.exists(created), "a file that did not exist must be removed"


def test_journal_keeps_the_pre_run_state_not_the_last_write():
    """The snapshot must be taken once. Re-snapshotting on each write would
    capture the worker's own output and make rollback a no-op."""
    delegate.ROOT = tempfile.mkdtemp()
    target = os.path.join(delegate.ROOT, "twice.txt")
    with open(target, "w", encoding="utf-8") as f:
        f.write("pristine")

    delegate.start_journal()
    delegate.tool_write_file("twice.txt", "first pass")
    delegate.tool_write_file("twice.txt", "second pass")
    delegate.rollback_journal()
    with open(target, encoding="utf-8") as f:
        assert f.read() == "pristine", "must go back before the FIRST write"


def test_rollback_reports_a_failure_rather_than_claiming_a_clean_tree():
    """An unrestorable file must surface, because main() only escalates onto a
    tree it actually restored."""
    delegate.ROOT = tempfile.mkdtemp()
    delegate.start_journal()
    delegate._JOURNAL[os.path.join(delegate.ROOT, "locked.bin")] = delegate._UNREADABLE

    restored, failures = delegate.rollback_journal()
    assert restored == 0, restored
    assert len(failures) == 1 and "never snapshotted" in failures[0], failures


def test_a_failure_after_edits_rolls_back_and_then_escalates():
    """The headline change. A backend dying mid-run used to leave a half-edited
    tree and refuse to escalate; 6 of the first 20 free failures were this. Now
    the tree goes back and the fallback runs from the caller's own state."""
    repo = tempfile.mkdtemp()
    with open(os.path.join(repo, "src.py"), "w", encoding="utf-8") as f:
        f.write("before\n")
    # Both local so resolve_backend does not demand an API key.
    cfg = {"backends": {"free": {"base_url": "http://localhost:20128/v1",
                                 "model": "auto/coding"},
                        "deepseek": {"base_url": "http://localhost:1/v1",
                                     "model": "deepseek-chat"}},
           "max_steps": 5, "temperature": 0.2, "max_tokens": 64,
           "request_timeout": 5}
    seen = []

    def stub(backend, task, *a, **k):
        seen.append(backend["model"])
        if len(seen) == 1:
            # First attempt really writes through the tools, then dies.
            delegate.tool_write_file("src.py", "half-finished edit\n")
            delegate.tool_write_file("stray.py", "should not survive\n")
            err = delegate.BackendError("HTTP 502: pool drained")
            err.edits, err.usage = 2, {"prompt_tokens": 1, "completion_tokens": 1,
                                       "total_tokens": 2, "calls": 1, "edits": 2}
            raise err
        return ("SUMMARY: did it properly",
                {"prompt_tokens": 9, "completion_tokens": 9, "total_tokens": 18,
                 "calls": 2, "edits": 1})

    code, out = _run_main(["delegate.py", "free", "do it", "--dir", repo],
                          stub, [], cfg=cfg)

    assert code == 0, f"expected the escalated run to succeed, got {code}: {out}"
    assert seen == ["auto/coding", "deepseek-chat"], f"should have escalated: {seen}"
    with open(os.path.join(repo, "src.py"), encoding="utf-8") as f:
        assert f.read() == "before\n", "the failed attempt's edit must be undone"
    assert not os.path.exists(os.path.join(repo, "stray.py")), \
        "a file created by the failed attempt must not survive"


def test_verify_is_not_claimed_when_the_worker_edited_nothing():
    """A zero-edit run used to run --verify against the caller's untouched tree,
    pass, print VERIFY PASSED and exit 0 -- reporting success for work that never
    happened. Verify must be skipped, said so distinctly, and exit non-zero."""
    repo = tempfile.mkdtemp()
    calls = []
    usage = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2,
             "calls": 1, "edits": 0}
    code, out = _run_main(
        ["delegate.py", "deepseek", "do nothing", "--dir", repo,
         "--verify", "exit 0"],
        ("SUMMARY: nothing needed changing", usage), calls)

    assert code == 3, f"expected exit 3 for a zero-edit run, got {code}"
    assert calls == [], f"verify must not run with no edits, but ran: {calls}"
    assert "NO EDITS MADE" in out, out
    assert "VERIFY PASSED" not in out, out


def test_verify_still_runs_when_the_worker_edited_something():
    """The guard must not swallow the normal path: one edit and verify runs."""
    repo = tempfile.mkdtemp()
    calls = []
    usage = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2,
             "calls": 1, "edits": 1}
    code, out = _run_main(
        ["delegate.py", "deepseek", "do it", "--dir", repo, "--verify", "exit 0"],
        ("SUMMARY: edited one file", usage), calls)

    assert code == 0, f"expected success, got {code}: {out}"
    assert calls == ["exit 0"], f"verify should have run once, got {calls}"
    assert "VERIFY PASSED" in out, out


def test_model_chain_leads_with_the_effective_model():
    cfg = {"backends": {"free": {"model": "a", "models": ["b", "a", "c"]}}}
    # Configured model first, dupes dropped: `models` only supplies spares.
    assert delegate.model_chain(cfg, "free") == ["a", "b", "c"]
    # A pin stands alone, like it disables the backend hop.
    assert delegate.model_chain(cfg, "free", model_override="z") == ["z"]
    assert delegate.model_chain(cfg, "nope") == []


def test_a_dead_model_id_retries_the_next_one_in_the_tier():
    """One dead model used to take the whole tier down (`auto/coding`,
    2026-10-21). The spare ids must be tried before escalating off the tier."""
    repo = tempfile.mkdtemp()
    cfg = {"backends": {"free": {"base_url": "http://localhost:20128/v1",
                                 "model": "dead", "models": ["alive"]},
                        "deepseek": {"base_url": "https://api.deepseek.com/v1",
                                     "api_key": "sk-test", "model": "deepseek-chat"}},
           "max_steps": 40, "temperature": 0.2, "max_tokens": 4096}
    seen = []
    usage = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2,
             "calls": 1, "edits": 1}

    def worker(backend, *a, **k):
        seen.append(backend["model"])
        if backend["model"] == "dead":
            raise delegate.BackendError("502 Model is unavailable", edits=0)
        return ("SUMMARY: done", usage)

    # Names `free` explicitly: it is no longer the default, and this checks its spares.
    code, out = _run_main(["delegate.py", "free", "do it", "--dir", repo], worker, [],
                          cfg=cfg)
    assert code == 0, f"expected the spare model to carry it: {code} {out}"
    assert seen == ["dead", "alive"], seen
    assert "deepseek" not in out, "must exhaust the tier's models before hopping"


def test_directory_plugin_is_current_and_policy_clean():
    # directory-plugin/ is what the Claude plugin directory accepts from an unverified org:
    # no hooks, no allowed-tools, only text/JSON/images. It is generated, so a stale copy
    # (someone edited skills/ and forgot to rebuild) fails here.
    import build_directory_plugin as bdp
    committed = os.path.join(os.path.dirname(os.path.abspath(__file__)), "directory-plugin")
    with tempfile.TemporaryDirectory() as tmp:
        fresh = os.path.join(tmp, "out")
        bdp.build(fresh)
        for dirpath, _, files in os.walk(fresh):
            for name in files:
                rel = os.path.relpath(os.path.join(dirpath, name), fresh)
                assert name.endswith((".md", ".json", ".png")) or name == "LICENSE", rel
                with open(os.path.join(fresh, rel), "rb") as f:
                    new = f.read()
                assert b"allowed-tools" not in new and not new.startswith(b"#!"), rel
                with open(os.path.join(committed, rel), "rb") as f:
                    assert f.read() == new, f"directory-plugin/{rel} is stale: run scripts/build_directory_plugin.py"
        n_fresh = sum(len(f) for _, _, f in os.walk(fresh))
        n_committed = sum(len(f) for _, _, f in os.walk(committed))
        assert n_fresh == n_committed, "directory-plugin/ has extra files: rebuild it"


if __name__ == "__main__":
    # The count is printed because a suite that stops early still prints a wall of
    # "ok" lines: on 2026-10-31 a teardown error ended the run at 35 of 52 checks
    # and the only difference was the absence of the last line. A total is harder
    # to skim past than a missing line.
    ran = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            ran += 1
            print(f"ok  {name}")
    print(f"all {ran} checks passed")
