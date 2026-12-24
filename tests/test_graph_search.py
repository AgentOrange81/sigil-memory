"""search --graph-depth: neighbor notes scored below BM25 (#42)."""
import json

from sigil import graph as graph_mod
from sigil import index as index_mod
from sigil.cli import main
from sigil.store import Entry, read_entry, write_entry


def _run(capsys, *argv):
    code = main(list(argv))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _vault(cfg):
    old = read_entry(write_entry(cfg.root, Entry(
        kind="fact", state="promoted", importance=0.8,
        summary="alpha is hosted on beta",
        evidence="`ping beta` returns 0% loss",
        ask="where is alpha hosted?",
    )))
    graph_mod.add_edge(cfg, "alpha", "located_in", "beta", note_id=old.id)
    new = read_entry(write_entry(cfg.root, Entry(
        kind="fact", state="promoted", importance=0.9,
        summary="alpha moved to gamma after the rack swap",
        evidence="`ping gamma` returns 0% loss",
        ask="where is alpha now?",
        supersedes=[old.id],
    )))
    graph_mod.add_edge(cfg, "alpha", "located_in", "gamma", note_id=new.id)
    graph_mod.close_superseded(cfg, [old.id], new)
    index_mod.reindex(cfg.root, cfg.db_path)
    return old, new


def test_correction_is_absent_at_depth_zero(cfg):
    old, new = _vault(cfg)
    rows = index_mod.search(cfg.db_path, "hosted on beta")
    ids = [r["id"] for r in rows]
    assert old.id in ids
    assert new.id not in ids


def test_correction_surfaces_at_depth_one(cfg):
    old, new = _vault(cfg)
    rows = index_mod.search(cfg.db_path, "hosted on beta")
    expanded = graph_mod.expand_search(cfg, rows, depth=1)
    ids = [r["id"] for r in expanded]
    assert ids.index(old.id) < ids.index(new.id)
    extra = next(r for r in expanded if r["id"] == new.id)
    assert extra["via"] == "graph"
    assert extra["score"] >= max(r["score"] for r in rows)


def test_empty_search_stays_empty(cfg):
    _vault(cfg)
    rows = index_mod.search(cfg.db_path, "zznohitxyz")
    assert rows == []
    assert graph_mod.expand_search(cfg, rows, depth=1) == []


def test_graph_does_not_steal_bm25_slots(cfg):
    old, new = _vault(cfg)
    rows = index_mod.search(cfg.db_path, "hosted on beta", limit=1)
    assert [r["id"] for r in rows] == [old.id]
    expanded = graph_mod.expand_search(cfg, rows, depth=1, limit=10)
    assert expanded[0]["id"] == old.id
    assert new.id in [r["id"] for r in expanded]


def test_cli_graph_depth(cfg, capsys):
    old, new = _vault(cfg)
    v = str(cfg.root)
    code, out, _err = _run(capsys, "--vault", v, "search", "--json", "hosted on beta")
    ids = [r["id"] for r in json.loads(out)]
    assert code == 0 and new.id not in ids
    code, out, _err = _run(capsys, "--vault", v, "search", "--json",
                           "--graph-depth", "1", "hosted on beta")
    rows = json.loads(out)
    assert code == 0
    assert any(r["id"] == new.id and r.get("via") == "graph" for r in rows)
    code, out, err = _run(capsys, "--vault", v, "search", "--graph-depth", "-1", "hosted on beta")
    assert code == 2 and "graph-depth" in err
