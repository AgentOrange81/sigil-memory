"""A note id is the id field, not a filename prefix (#13).

Fabric ids are 1–64 characters and may contain `-`, and they share a vault with 8-hex ids.
`ab` is a real note, a prefix of `abcd1234`, and a prefix of `ab-cd`. The lookup has to tell
those apart, and an id that is none of them must not land an edge in a neighbour.
"""

import pytest

from sigil import graph as graph_mod
from sigil.store import Entry, find_entry, read_entry, write_entry


def _plant(cfg, eid: str, summary: str) -> None:
    write_entry(cfg.root, Entry(id=eid, kind="fact", summary=summary, evidence="fixture"))


def _nest_short_id(cfg) -> None:
    """Put `ab` under a subdirectory so directory order yields the longer names first.

    `rglob` yields a directory's own files before it descends. With the traps in `notes/` and
    the short id one level down, the first filename hit for `ab` is always a different note.
    """
    _plant(cfg, "ab", "the short id note")
    path = find_entry(cfg.root, "ab")
    nested = cfg.root / "notes" / "imported"
    nested.mkdir()
    path.rename(nested / path.name)


def test_exact_short_id_wins_over_longer_and_hyphenated_ids(cfg):
    _plant(cfg, "abcd1234", "the long id note")
    _plant(cfg, "ab-cd", "a fabric id with a hyphen")
    _nest_short_id(cfg)

    assert read_entry(find_entry(cfg.root, "ab")).id == "ab"
    assert read_entry(find_entry(cfg.root, "abcd1234")).id == "abcd1234"
    assert read_entry(find_entry(cfg.root, "ab-cd")).id == "ab-cd"

    assert graph_mod.record_edge(cfg, "ab", "widget:measured_as:v2") is True
    assert read_entry(find_entry(cfg.root, "ab")).edges == ["widget:measured_as:v2"]
    assert read_entry(find_entry(cfg.root, "abcd1234")).edges == []
    assert read_entry(find_entry(cfg.root, "ab-cd")).edges == []


def test_a_missing_id_is_none_and_record_edge_reports_it(cfg):
    _plant(cfg, "abcd1234", "the long id note")
    _plant(cfg, "ab-cd", "a fabric id with a hyphen")
    neighbour = find_entry(cfg.root, "abcd1234").read_text(encoding="utf-8")

    assert find_entry(cfg.root, "abc") is None
    assert find_entry(cfg.root, "ab") is None
    with pytest.raises(ValueError, match="'abc' matches no entry"):
        graph_mod.record_edge(cfg, "abc", "widget:measured_as:v2")
    assert find_entry(cfg.root, "abcd1234").read_text(encoding="utf-8") == neighbour
    assert read_entry(find_entry(cfg.root, "ab-cd")).edges == []
