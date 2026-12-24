"""Deterministic wiki compile (#35)."""
from sigil import graph as graph_mod
from sigil import wiki as wiki_mod
from sigil.cli import main
from sigil.store import Entry, read_entry, write_entry


def _run(capsys, *argv):
    code = main(list(argv))
    return code, capsys.readouterr().out


def test_below_threshold_writes_no_entity_page(cfg):
    graph_mod.add_edge(cfg, "alpha", "depends_on", "beta")
    report = wiki_mod.build(cfg, min_live=2)
    assert report["pages"] == 0
    ents = wiki_mod.wiki_dir(cfg) / "entities"
    assert (wiki_mod.wiki_dir(cfg) / "index.md").exists()
    assert not ents.exists() or list(ents.glob("*.md")) == []


def test_two_live_edges_write_a_page(cfg):
    graph_mod.add_edge(cfg, "alpha", "depends_on", "beta")
    graph_mod.add_edge(cfg, "alpha", "used_by", "gamma")
    report = wiki_mod.build(cfg, min_live=2)
    # alpha has 2; beta and gamma have 1 each
    assert report["pages"] == 1
    page = (wiki_mod.wiki_dir(cfg) / "entities" / "alpha.md").read_text()
    assert "## Graph" in page and "depends_on" in page and "used_by" in page
    index = (wiki_mod.wiki_dir(cfg) / "index.md").read_text()
    assert "[[alpha]]" in index and "2 live" in index


def test_rebuild_is_byte_identical(cfg):
    graph_mod.add_edge(cfg, "alpha", "depends_on", "beta")
    graph_mod.add_edge(cfg, "alpha", "used_by", "gamma")
    wiki_mod.build(cfg, min_live=2)
    first = (wiki_mod.wiki_dir(cfg) / "index.md").read_bytes()
    page = (wiki_mod.wiki_dir(cfg) / "entities" / "alpha.md").read_bytes()
    wiki_mod.build(cfg, min_live=2)
    assert (wiki_mod.wiki_dir(cfg) / "index.md").read_bytes() == first
    assert (wiki_mod.wiki_dir(cfg) / "entities" / "alpha.md").read_bytes() == page


def test_closed_edge_does_not_count(cfg):
    e1 = graph_mod.add_edge(cfg, "alpha", "depends_on", "beta")
    graph_mod.add_edge(cfg, "alpha", "used_by", "gamma")
    graph_mod.invalidate(cfg, e1)
    report = wiki_mod.build(cfg, min_live=2)
    assert report["pages"] == 0


def test_stale_page_is_removed_on_rebuild(cfg):
    e1 = graph_mod.add_edge(cfg, "alpha", "depends_on", "beta")
    graph_mod.add_edge(cfg, "alpha", "used_by", "gamma")
    wiki_mod.build(cfg, min_live=2)
    assert (wiki_mod.wiki_dir(cfg) / "entities" / "alpha.md").exists()
    graph_mod.invalidate(cfg, e1)
    wiki_mod.build(cfg, min_live=2)
    assert not (wiki_mod.wiki_dir(cfg) / "entities" / "alpha.md").exists()


def test_promoted_carrier_is_a_claim_raw_is_not(cfg):
    promoted = read_entry(write_entry(cfg.root, Entry(
        kind="fact", state="promoted", summary="SQLite is the derived index",
        evidence="rm index.db; sigil reindex", importance=0.8,
    )))
    raw = read_entry(write_entry(cfg.root, Entry(
        kind="fact", state="raw", summary="this must not appear in the wiki",
        evidence="not gated", importance=0.1,
    )))
    graph_mod.add_edge(cfg, "alpha", "depends_on", "sqlite", note_id=promoted.id)
    graph_mod.add_edge(cfg, "alpha", "used_by", "search", note_id=raw.id)
    wiki_mod.build(cfg, min_live=2)
    page = (wiki_mod.wiki_dir(cfg) / "entities" / "alpha.md").read_text()
    assert f"- [{promoted.id}] SQLite is the derived index" in page
    assert "this must not appear in the wiki" not in page
    assert promoted.id in page and f"sources: [\"{promoted.id}\"]" in page


def test_search_does_not_index_wiki(cfg, capsys):
    graph_mod.add_edge(cfg, "zzwikiisol", "depends_on", "beta")
    graph_mod.add_edge(cfg, "zzwikiisol", "used_by", "gamma")
    wiki_mod.build(cfg, min_live=2)
    page = (wiki_mod.wiki_dir(cfg) / "entities" / "zzwikiisol.md").read_text()
    assert "zzwikiisol" in page
    code, out = _run(capsys, "--vault", str(cfg.root), "search", "zzwikiisol")
    assert code == 1 and "zzwikiisol" not in out


def test_cli_wiki_build(cfg, capsys):
    graph_mod.add_edge(cfg, "alpha", "depends_on", "beta")
    graph_mod.add_edge(cfg, "alpha", "used_by", "gamma")
    code, out = _run(capsys, "--vault", str(cfg.root), "wiki", "build")
    assert code == 0 and "1 pages" in out and "min_live=2" in out
