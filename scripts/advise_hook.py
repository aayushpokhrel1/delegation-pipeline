#!/usr/bin/env python3
"""Print the `delegate advise` line once per session, as a UserPromptSubmit hook.

Claude Code runs this at the first prompt of a session and adds whatever it prints
on plain stdout to that session's context, so the orchestrator sees the recommended
model and effort without anyone typing a command. It is advise only: it runs no
model and sends nothing anywhere. It prints at most once per session, and prints
nothing at all when the session already runs the advice.

Which fields the hook payload carries is not assumed: `advise.current_setting`
accepts the payload's own `model`/`effort` if present and otherwise falls back to
the transcript. Stdlib only, Python 3.8+.
"""
import datetime
import json
import os
import re
import sys
import tempfile
import threading

# A hook must never block or break a prompt, so the history scan (transcripts plus
# the ledger) gets this long and no longer; past it the line says history was not
# loaded.
HOOK_HISTORY_SECONDS = 2.5

MARKER_DIR = os.path.join(tempfile.gettempdir(), "delegate-advise")


def _claim_session(session_id):
    """True when this run is the first to handle `session_id`, False otherwise.

    An O_EXCL create is the whole mechanism: the file's existence is the marker, and
    a second run for the same session loses the race and stays silent.
    """
    safe_name = re.sub(r"[^A-Za-z0-9_-]", "_", session_id)
    os.makedirs(MARKER_DIR, exist_ok=True)
    try:
        fd = os.open(os.path.join(MARKER_DIR, safe_name),
                     os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return False
    os.close(fd)
    return True


def main():
    try:
        payload = json.loads(sys.stdin.read())
    except Exception:
        return
    if not isinstance(payload, dict):
        return
    session_id = payload.get("session_id")
    if not isinstance(session_id, str) or not session_id:
        return
    try:
        if not _claim_session(session_id):
            return
    except Exception:
        return

    try:
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        import advise
        import delegate

        repo = payload.get("cwd") or os.getcwd()
        tasks = [advise.classify(payload.get("prompt") or "")]
        model, effort = advise.current_setting(payload, advise.PROJECTS_DIR)
        try:
            adv = advise.advisor_config(delegate.load_config())
        except SystemExit:
            # load_config calls die() on a broken config. A hook cannot die.
            adv = advise.advisor_config({})

        since = (datetime.datetime.now(datetime.timezone.utc)
                 - datetime.timedelta(days=advise.HISTORY_DAYS))
        found = {}

        def _scan():
            found["sessions"] = advise.load_sessions(
                advise.PROJECTS_DIR, since, only_cwd=repo)
            found["ledger"] = delegate.read_ledger()

        worker = threading.Thread(target=_scan, daemon=True)
        worker.start()
        worker.join(timeout=HOOK_HISTORY_SECONDS)
        if worker.is_alive():
            sessions, ledger = None, []
        else:
            sessions = found.get("sessions")
            ledger = found.get("ledger") or []

        line = advise.advise_line(repo, tasks, model, effort, adv, sessions, ledger)
        if line is not None:
            print(line)
    except Exception:
        pass


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
