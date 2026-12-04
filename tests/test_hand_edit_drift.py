"""A hand edit of a note is visible to the next search, without `sigil reindex` (#18).

`refresh_if_stale` compares `PRAGMA user_version` and nothing else, so on a current schema it cannot
see drift. Search never opened the notes directory. The search path now stats notes/ and entities/,
and rebuilds when the newest mtime is later than `meta.indexed_at`.

`sigil reindex` stays the explicit repair. A second search must not rebuild again, and a reindex
that finds the database locked must leave the search on the index already there.
"""
from __future__ import annotations

import sqlite3
import subprocess
import sys
from pathlib import Path

from sigil import index as index_mod
from sigil import mcp as mcp_mod
from sigil.cli import main
from sigil.store import Entry, write_entry

SUMMARY = "the original summary before the hand edit"
EDITED = "zanzibar-quokka hand edit for drift test"


def run_cli(*args):
    return subprocess.run([sys.executable, "-m", "sigil", *args], capture_output=True, text=True,
                          timeout=60, stdin=subprocess.DEVNULL)


def _note(vault: Path) -> Path:
    hits = list((vault / "notes").glob("*.md"))
    assert len(hits) == 1, hits
    return hits[0]


def _hand_edit(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new), encoding="utf-8")


def test_refresh_if_stale_ignores_a_hand_edit_and_search_does_not(cfg):
    """The two halves: schema refresh is blind to mtime, and the search path is not."""
    entry = Entry(kind="conclusion", state="promoted", summary=SUMMARY, evidence="fixture")
    write_entry(cfg.root, entry)
    index_mod.reindex(cfg.root, cfg.db_path)
    _hand_edit(next(cfg.root.glob("notes/*.md")), SUMMARY, EDITED)

    assert index_mod.refresh_if_stale(cfg) is None
    assert index_mod.search(cfg.db_path, "zanzibar-quokka") == []

    note = index_mod.refresh_if_edited(cfg)
    assert note and "reindexed" in note, note
    rows = index_mod.search(cfg.db_path, "zanzibar-quokka")
    assert rows and rows[0]["summary"] == EDITED
    assert index_mod.refresh_if_edited(cfg) is None


def test_the_second_search_does_not_reindex_again(cfg, monkeypatch):
    entry = Entry(kind="conclusion", state="promoted", summary=SUMMARY, evidence="fixture")
    write_entry(cfg.root, entry)
    index_mod.reindex(cfg.root, cfg.db_path)
    _hand_edit(next(cfg.root.glob("notes/*.md")), SUMMARY, EDITED)

    calls = {"n": 0}
    real = index_mod.reindex

    def counting(root, db):
        calls["n"] += 1
        return real(root, db)

    monkeypatch.setattr(index_mod, "reindex", counting)
    first = mcp_mod._search(cfg, {"query": "zanzibar-quokka"})
    second = mcp_mod._search(cfg, {"query": "zanzibar-quokka"})
    assert calls["n"] == 1, calls
    assert first["hits"] and first["hits"][0]["summary"] == EDITED
    assert second["hits"] and second["hits"][0]["summary"] == EDITED


def test_a_locked_reindex_searches_the_existing_index(cfg, monkeypatch, capsys):
    entry = Entry(kind="conclusion", state="promoted", summary=SUMMARY, evidence="fixture")
    write_entry(cfg.root, entry)
    index_mod.reindex(cfg.root, cfg.db_path)
    _hand_edit(next(cfg.root.glob("notes/*.md")), SUMMARY, EDITED)

    def locked(root, db):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(index_mod, "reindex", locked)
    assert index_mod.refresh_if_edited(cfg) is None
    assert index_mod.search(cfg.db_path, "zanzibar-quokka") == []
    assert index_mod.search(cfg.db_path, "original summary")

    code = main(["--vault", str(cfg.root), "search", "original summary"])
    assert code == 0
    assert "original summary" in capsys.readouterr().out


def test_cli_search_finds_a_hand_edit_without_reindex(tmp_path):
    """The issue's repro: edit the summary on disk, then search, with no reindex in between."""
    vault = tmp_path / "vault"
    assert run_cli("--vault", str(vault), "init").returncode == 0
    written = run_cli("--vault", str(vault), "write", "--state", "promoted", "--summary", SUMMARY,
                      "--evidence", "fixture")
    assert written.returncode == 0, written.stderr
    _hand_edit(_note(vault), SUMMARY, EDITED)

    found = run_cli("--vault", str(vault), "search", "zanzibar-quokka")
    assert found.returncode == 0, found.stderr
    assert EDITED in found.stdout
    assert "promoted" in found.stdout and "conclusion" in found.stdout
    assert "notes newer than the index" in found.stderr

    again = run_cli("--vault", str(vault), "search", "zanzibar-quokka")
    assert again.returncode == 0, again.stderr
    assert EDITED in again.stdout
    assert "notes newer than the index" not in again.stderr
