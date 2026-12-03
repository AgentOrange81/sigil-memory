"""A refused `--edge` must not leave a half-applied supersession (#12).

`sigil write` stores the note before it asserts edges, so a bad predicate cannot cost the memory.
It used to return 2 before `close_superseded()` and `reindex()`: the note sat on disk carrying
`supersedes`, the next reindex demoted the old claim, and the old window stayed open because
nothing wrote the closure. The refused spec stayed in the markdown, so every later rebuild
reported it.

The failure path now drops the refused specs, closes the supersession, reindexes, and still
exits 2 with the bad specs on stderr. A lone bad `--edge` with no `--supersedes` does the same
for the note itself: exit 2, indexed, audit clean.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

OLD_SUMMARY = "DOCP 3200 with FCLK 1600 is stable on the TRX40"
NEW_SUMMARY = "DOCP 3600 is the correction that arrived with a bad edge"
LONE_SUMMARY = "a note whose only edge spec was refused"


def run_cli(*args):
    return subprocess.run([sys.executable, "-m", "sigil", *args], capture_output=True, text=True,
                          timeout=60, stdin=subprocess.DEVNULL)


def vault_of(tmp_path):
    vault = tmp_path / "vault"
    assert run_cli("--vault", str(vault), "init").returncode == 0
    return vault


def write(vault, *args):
    return run_cli("--vault", str(vault), "write", *args)


def note_text(vault, summary):
    hits = [p for p in Path(vault).glob("notes/*.md") if summary in p.read_text(encoding="utf-8")]
    assert len(hits) == 1, hits
    return hits[0].read_text(encoding="utf-8")


def search_rows(vault, query):
    proc = run_cli("--vault", str(vault), "search", "--json", query)
    assert proc.returncode == 0, proc.stderr + proc.stdout
    return json.loads(proc.stdout)


def audit(vault):
    proc = run_cli("--vault", str(vault), "audit")
    report = json.loads(proc.stdout)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert report["problems"] == []
    assert report["edges_not_in_markdown"] == []
    assert report["schema_version"] == 3
    return report


def seed_old(vault):
    proc = write(vault, "--kind", "decision", "--state", "promoted", "--summary", OLD_SUMMARY,
                 "--evidence", "0 MC25 lines in 3 boots", "--importance", "0.9",
                 "--edge", "TRX40:measured_as:DOCP 3200")
    assert proc.returncode == 0, proc.stderr
    return Path(proc.stdout.strip()).name.split("-")[0]


def test_bad_edge_with_supersedes_closes_indexes_and_exits_2(tmp_path):
    """The issue's command: a bad `--edge` plus `--supersedes` exits 2, and the correction is whole."""
    vault = vault_of(tmp_path)
    old = seed_old(vault)
    proc = write(vault, "--state", "promoted", "--summary", NEW_SUMMARY, "--supersedes", old,
                 "--edge", "not-a-spec")
    assert proc.returncode == 2, proc.stderr
    assert "--edge wants src:predicate:dst, got 'not-a-spec'" in proc.stderr
    assert "not-a-spec" not in note_text(vault, NEW_SUMMARY)
    assert "supersedes:" in note_text(vault, NEW_SUMMARY)

    report = audit(vault)
    assert report["entries"] == 2

    fresh = search_rows(vault, "bad edge")
    assert fresh[0]["summary"] == NEW_SUMMARY
    new_id = fresh[0]["id"]
    stale = search_rows(vault, "DOCP 3200")
    old_row = next(r for r in stale if r["id"] == old)
    assert old_row["superseded_by"] == new_id, old_row

    old_md = note_text(vault, OLD_SUMMARY)
    assert "edge_closures:" in old_md, old_md
    timeline = run_cli("--vault", str(vault), "timeline", "TRX40")
    assert timeline.returncode == 0, timeline.stderr
    stale_lines = [ln for ln in timeline.stdout.splitlines() if "docp-3200" in ln]
    assert len(stale_lines) == 1, timeline.stdout
    assert "→ now" not in stale_lines[0], stale_lines[0]

    db = vault / ".sigil" / "index.db"
    for path in (db, Path(str(db) + "-wal"), Path(str(db) + "-shm")):
        path.unlink(missing_ok=True)
    rebuilt = run_cli("--vault", str(vault), "reindex")
    assert rebuilt.returncode == 0, rebuilt.stderr
    assert "skipped:" not in rebuilt.stdout and "skipped:" not in rebuilt.stderr
    assert "1 closed" in rebuilt.stdout or "(1 closed)" in rebuilt.stdout, rebuilt.stdout
    again = run_cli("--vault", str(vault), "timeline", "TRX40")
    stale_lines = [ln for ln in again.stdout.splitlines() if "docp-3200" in ln]
    assert stale_lines and "→ now" not in stale_lines[0], again.stdout


def test_bad_predicate_keeps_the_good_edge_and_closes(tmp_path):
    """A refused predicate does not block the edges that parsed, nor the supersession."""
    vault = vault_of(tmp_path)
    old = seed_old(vault)
    proc = write(vault, "--state", "promoted", "--summary", NEW_SUMMARY,
                 "--evidence", "3 consecutive boots, 0 MCE lines each",
                 "--supersedes", old,
                 "--edge", "TRX40:measured_as:DOCP 3600",
                 "--edge", "TRX40:likes:DOCP 3600")
    assert proc.returncode == 2, proc.stderr
    assert "predicate 'likes' is not in the vocabulary" in proc.stderr
    assert "closed edge" in proc.stderr
    text = note_text(vault, NEW_SUMMARY)
    assert "TRX40:measured_as:DOCP 3600" in text
    assert "likes" not in text

    audit(vault)
    fresh = search_rows(vault, "bad edge")
    assert fresh[0]["id"]
    old_row = next(r for r in search_rows(vault, "DOCP 3200") if r["id"] == old)
    assert old_row["superseded_by"] == fresh[0]["id"]

    timeline = run_cli("--vault", str(vault), "timeline", "TRX40")
    lines = [ln for ln in timeline.stdout.splitlines() if ln.strip()]
    stale = [ln for ln in lines if "docp-3200" in ln]
    live = [ln for ln in lines if "docp-3600" in ln]
    assert len(stale) == 1 and "→ now" not in stale[0], lines
    assert len(live) == 1 and "→ now" in live[0], lines


def test_lone_bad_edge_exits_2_and_leaves_a_clean_indexed_vault(tmp_path):
    """No `--supersedes`: the refused edge still costs the claim, never the memory or the audit."""
    vault = vault_of(tmp_path)
    proc = write(vault, "--summary", LONE_SUMMARY, "--edge", "not-a-spec")
    assert proc.returncode == 2, proc.stderr
    assert "--edge wants src:predicate:dst, got 'not-a-spec'" in proc.stderr
    text = note_text(vault, LONE_SUMMARY)
    assert "not-a-spec" not in text
    assert "edge_closures:" not in text
    assert "supersedes:" not in text

    report = audit(vault)
    assert report["entries"] == 1
    rows = search_rows(vault, "only edge spec")
    assert rows[0]["summary"] == LONE_SUMMARY
    assert rows[0].get("superseded_by") is None

    rebuilt = run_cli("--vault", str(vault), "reindex")
    assert rebuilt.returncode == 0, rebuilt.stderr
    assert "skipped:" not in rebuilt.stdout and "skipped:" not in rebuilt.stderr
